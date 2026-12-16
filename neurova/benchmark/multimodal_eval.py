# -*- coding: utf-8 -*-
"""V16 多模态评测执行器（图像 OCR / 音频音名 / 语音转写 + VQA 分发）。

不接付费模型、不造分：
- 图像：31 道 fixture 内存渲染 PNG，本地 OCR 引擎（`knowledge.ocr_engines`
  单源，缺省 RapidOCR）读出文字，`exactAnswer` 判分；
- 音频：10 道纯音 WAV 标准库合成，FFT 主频→十二平均律音名；
- 语音：10 道英文句子由本地 TTS 合成 WAV，再由本地 Whisper ASR（显式
  language=en）转写文本，`exactAnswer` 判分（仅 Windows SAPI5 + 本地模型
  均可用时注册）。
无对应执行器或显式 `NEUROVA_MULTIMODAL_EXECUTOR=off` 时不注册该切片，
multimodal-v1 无任何切片时保持 `wired=false`；运行时故障走 suite_eval 既有
infra_answer 事实记录，静默不造假。
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import os
import re
import sys
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

ENV_EXECUTOR = "NEUROVA_MULTIMODAL_EXECUTOR"
_FIXTURE_MARKER = re.compile(r"\[fixture:([A-Za-z0-9_-]+)\]")

#: (fixtureId, 图片内文字/gold)；全部单 token ASCII，避免 OCR 空格/换行歧义。
IMAGE_FIXTURES: Tuple[Tuple[str, str], ...] = (
    ("mm01", "ORDER-4821"),
    ("mm02", "CODE-73K"),
    ("mm03", "ZEBRA-908"),
    ("mm04", "ALPHA-15"),
    ("mm05", "DELTA-227"),
    ("mm06", "OMEGA-640"),
    ("mm07", "TIGER-311"),
    ("mm08", "RIVER-805"),
    ("mm09", "CLOUD-492"),
    ("mm10", "STONE-760"),
    ("mm11", "LIGHT-128"),
    ("mm12", "NORTH-564"),
    ("mm13", "SOUTH-239"),
    ("mm14", "GREEN-901"),
    ("mm15", "BERRY-457"),
    ("mm16", "APPLE-318"),
    ("mm17", "MUSIC-672"),
    ("mm18", "PIANO-845"),
    ("mm19", "TRAIN-206"),
    ("mm20", "HARBOR-731"),
    ("mm21", "BREAD-519"),
    ("mm22", "CHAIR-284"),
    ("mm23", "TABLE-637"),
    ("mm24", "WATER-402"),
    ("mm25", "FLAME-916"),
    ("mm26", "PEARL-350"),
    ("mm27", "ROBIN-728"),
    ("mm28", "SWIFT-149"),
    ("mm29", "VAPOR-506"),
    ("mm30", "WHEAT-873"),
    ("mm31", "YACHT-294"),
)

_FIXTURE_TEXT: Dict[str, str] = dict(IMAGE_FIXTURES)

#: (audioFixtureId, 音名)；纯音正弦 WAV 由标准库确定性合成，FFT 判音名。
AUDIO_FIXTURES: Tuple[Tuple[str, str], ...] = (
    ("au01", "C4"),
    ("au02", "D4"),
    ("au03", "E4"),
    ("au04", "F4"),
    ("au05", "G4"),
    ("au06", "A4"),
    ("au07", "B4"),
    ("au08", "C5"),
    ("au09", "D5"),
    ("au10", "E5"),
)
_AUDIO_NOTE: Dict[str, str] = dict(AUDIO_FIXTURES)
_AUDIO_MARKER = re.compile(r"\[audio:([A-Za-z0-9_-]+)\]")
_NOTE_SEMITONES = {
    "C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5,
    "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11,
}
_NOTE_NAMES = (
    "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B",
)

#: (speechFixtureId, 英文句子/gold)；本地 SAPI5 TTS 合成，Whisper en 转写。
SPEECH_FIXTURES: Tuple[Tuple[str, str], ...] = (
    ("sp01", "Please open the report file."),
    ("sp02", "Create a new document now."),
    ("sp03", "The server is running normally."),
    ("sp04", "Send the email to the manager."),
    ("sp05", "Save the changes before closing."),
    ("sp06", "Check the weather forecast today."),
    ("sp07", "Read the latest news headline."),
    ("sp08", "Start the backup process now."),
    ("sp09", "The project is ready for review."),
    ("sp10", "Close the window after the meeting."),
)
_SPEECH_TEXT: Dict[str, str] = dict(SPEECH_FIXTURES)
_SPEECH_MARKER = re.compile(r"\[speech:([A-Za-z0-9_-]+)\]")
_SPEECH_ASR: Any = None
_SPEECH_ASR_LOCK = threading.RLock()
_FONT_PATHS = (
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


def multimodalExecutorAvailable() -> bool:
    """是否有可执行的本地图像 OCR 引擎（显式 env off 时始终 False）。"""
    raw = str(os.environ.get(ENV_EXECUTOR) or "").strip().lower()
    if raw in ("0", "off", "false", "no"):
        return False
    return (
        importlib.util.find_spec("rapidocr_onnxruntime") is not None
        or importlib.util.find_spec("rapidocr") is not None
    ) and importlib.util.find_spec("PIL") is not None


def multimodalAudioExecutorAvailable() -> bool:
    """是否有可执行的本地音频音名分析器（纯音 FFT，无外部模型）。"""
    raw = str(os.environ.get(ENV_EXECUTOR) or "").strip().lower()
    if raw in ("0", "off", "false", "no"):
        return False
    return importlib.util.find_spec("numpy") is not None


def multimodalSpeechExecutorAvailable() -> bool:
    """本地 SAPI5 TTS + Whisper 模型均可用时才暴露语音切片。"""
    raw = str(os.environ.get(ENV_EXECUTOR) or "").strip().lower()
    if raw in ("0", "off", "false", "no"):
        return False
    if sys.platform != "win32":
        return False
    for moduleName in ("comtypes", "whisper", "soundfile", "torch"):
        if importlib.util.find_spec(moduleName) is None:
            return False
    try:
        from neurova.core.data_root import repoAsset

        return repoAsset("models", "asr", "whisper", "base.pt").exists()
    except Exception:  # noqa: BLE001
        return False


def fixturePrompt(fixtureId: str) -> str:
    """生成题面；只暴露 fixtureId，不泄露 gold 文字。"""
    if fixtureId not in _FIXTURE_TEXT:
        raise KeyError("未知多模态 fixture: %s" % fixtureId)
    return "请读取图片中的编号并原样返回，不要解释。[fixture:%s]" % fixtureId


def audioFixturePrompt(fixtureId: str) -> str:
    if fixtureId not in _AUDIO_NOTE:
        raise KeyError("未知音频 fixture: %s" % fixtureId)
    return "请识别音频中的音名并原样返回（格式为字母加八度）。[audio:%s]" % fixtureId


def audioFixtureNote(fixtureId: str) -> str:
    if fixtureId not in _AUDIO_NOTE:
        raise KeyError("未知音频 fixture: %s" % fixtureId)
    return _AUDIO_NOTE[fixtureId]


def audioFixtureIdFromPrompt(prompt: str) -> str:
    match = _AUDIO_MARKER.search(str(prompt or ""))
    if not match:
        raise ValueError("题面缺少 [audio:<id>] 标记")
    fixtureId = match.group(1)
    if fixtureId not in _AUDIO_NOTE:
        raise KeyError("未知音频 fixture: %s" % fixtureId)
    return fixtureId


def speechFixturePrompt(fixtureId: str) -> str:
    if fixtureId not in _SPEECH_TEXT:
        raise KeyError("未知语音 fixture: %s" % fixtureId)
    return "请听音频并把句子原样转写出来，不要解释。[speech:%s]" % fixtureId


def speechFixtureText(fixtureId: str) -> str:
    if fixtureId not in _SPEECH_TEXT:
        raise KeyError("未知语音 fixture: %s" % fixtureId)
    return _SPEECH_TEXT[fixtureId]


def speechFixtureIdFromPrompt(prompt: str) -> str:
    match = _SPEECH_MARKER.search(str(prompt or ""))
    if not match:
        raise ValueError("题面缺少 [speech:<id>] 标记")
    fixtureId = match.group(1)
    if fixtureId not in _SPEECH_TEXT:
        raise KeyError("未知语音 fixture: %s" % fixtureId)
    return fixtureId


def renderFixtureSpeech(fixtureId: str) -> bytes:
    """本地 SAPI5 英文 TTS 合成 WAV 字节（仅 Windows 可用时调用）。"""
    text = speechFixtureText(fixtureId)

    async def _synth() -> bytes:
        from neurova.tts.sapi5_tts import SAPI5TTS

        tts = SAPI5TTS(voice_name="Zira")
        if not await tts.initialize():
            raise RuntimeError("tts_unavailable")
        try:
            audio = await tts.synthesize(text)
        finally:
            await tts.shutdown()
        if not audio:
            raise RuntimeError("tts_failed")
        return audio

    return asyncio.run(_synth())


def _getSpeechAsr() -> Any:
    global _SPEECH_ASR
    with _SPEECH_ASR_LOCK:
        if _SPEECH_ASR is None:
            from neurova.asr.manager import ASRConfig, ASRManager
            from neurova.core.data_root import repoAsset

            manager = ASRManager(ASRConfig(
                engine="whisper",
                auto_download=False,
                local_whisper_consent=True,
                model_path=str(repoAsset("models", "asr", "whisper")),
            ))
            if not asyncio.run(manager.initialize()):
                raise RuntimeError("asr_unavailable")
            _SPEECH_ASR = manager
        return _SPEECH_ASR


def transcribeSpeech(audioBytes: bytes) -> str:
    """本地 Whisper 英文转写；失败显式抛错（由 suite_eval 记 infra_answer）。"""
    manager = _getSpeechAsr()
    result = asyncio.run(manager.transcribe(audioBytes, language="en"))
    text = str((result or {}).get("text") or "").strip()
    if not text or (result or {}).get("error"):
        raise RuntimeError("asr_failed: %s" % ((result or {}).get("error") or "empty"))
    return text


def _noteFrequency(note: str) -> float:
    raw = str(note or "").strip().upper()
    if len(raw) < 2 or raw[:-1] not in _NOTE_SEMITONES:
        raise ValueError("非法音名: %s" % note)
    octave = int(raw[-1])
    midi = 12 * (octave + 1) + _NOTE_SEMITONES[raw[:-1]]
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _frequencyNote(freq: float) -> str:
    import math

    midiValue = int(round(69 + 12 * math.log2(max(1e-6, float(freq)) / 440.0)))
    return "%s%d" % (_NOTE_NAMES[midiValue % 12], midiValue // 12 - 1)


def renderFixtureAudio(fixtureId: str) -> bytes:
    """确定性合成 0.35s / 16kHz / 16-bit mono 纯音 WAV 字节。"""
    import math
    import struct
    import wave

    note = audioFixtureNote(fixtureId)
    frequency = _noteFrequency(note)
    sampleRate = 16000
    durationSeconds = 0.35
    totalSamples = int(sampleRate * durationSeconds)
    frames = bytearray()
    amplitude = 0.6 * 32767
    for index in range(totalSamples):
        # 10ms 淡入淡出，避免首尾爆音影响频谱
        edge = min(index, totalSamples - 1 - index) / 160.0
        envelope = min(1.0, edge)
        value = int(amplitude * envelope * math.sin(
            2.0 * math.pi * frequency * index / sampleRate
        ))
        frames.extend(struct.pack("<h", value))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sampleRate)
        writer.writeframes(bytes(frames))
    return buffer.getvalue()


def recognizeToneNote(audioBytes: bytes) -> str:
    """对 WAV 做 FFT 取主频并映射到最近十二平均律音名。"""
    import wave

    import numpy as np

    with wave.open(io.BytesIO(audioBytes), "rb") as reader:
        sampleRate = reader.getframerate()
        channels = reader.getnchannels()
        frames = reader.readframes(reader.getnframes())
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float64)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if samples.size == 0:
        raise ValueError("空音频")
    windowed = samples * np.hanning(samples.size)
    spectrum = np.abs(np.fft.rfft(windowed))
    frequencies = np.fft.rfftfreq(samples.size, d=1.0 / sampleRate)
    peakFrequency = float(frequencies[int(np.argmax(spectrum[1:])) + 1])
    return _frequencyNote(peakFrequency)


def fixtureText(fixtureId: str) -> str:
    if fixtureId not in _FIXTURE_TEXT:
        raise KeyError("未知多模态 fixture: %s" % fixtureId)
    return _FIXTURE_TEXT[fixtureId]


def fixtureIdFromPrompt(prompt: str) -> str:
    match = _FIXTURE_MARKER.search(str(prompt or ""))
    if not match:
        raise ValueError("题面缺少 [fixture:<id>] 标记")
    fixtureId = match.group(1)
    if fixtureId not in _FIXTURE_TEXT:
        raise KeyError("未知多模态 fixture: %s" % fixtureId)
    return fixtureId


def renderTextPng(text: str) -> bytes:
    """确定性渲染黑字白底 PNG（返回字节，不落盘）。"""
    from PIL import Image, ImageDraw, ImageFont

    fontSize = 64
    font = None
    for path in _FONT_PATHS:
        try:
            font = ImageFont.truetype(path, fontSize)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()
    probe = Image.new("RGB", (8, 8), "white")
    draw = ImageDraw.Draw(probe)
    bbox = draw.textbbox((0, 0), text, font=font)
    width = max(240, int(bbox[2] - bbox[0]) + 120)
    height = max(120, int(bbox[3] - bbox[1]) + 120)
    image = Image.new("RGB", (width, height), "white")
    ImageDraw.Draw(image).text(
        (60, max(40, (height - int(bbox[3] - bbox[1])) // 2)),
        text, fill="black", font=font,
    )
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def renderFixtureImage(fixtureId: str) -> bytes:
    """确定性渲染 OCR fixture 图（黑字白底 PNG）。"""
    return renderTextPng(fixtureText(fixtureId))


def ocrImageText(image: bytes) -> Tuple[str, float]:
    """本地 OCR 单点：返回 (文本, 置信度)；引擎不可用显式抛错。"""
    from neurova.knowledge.ocr_engines import selectOcrEngine

    engine = selectOcrEngine()
    if not engine.available():
        raise RuntimeError("ocr_unavailable")
    text, confidence, _name = engine.recognize(image)
    return str(text or "").strip(), float(confidence or 0.0)


def multimodalTaskSpecs() -> List[Dict[str, str]]:
    """任务规格：id/prompt/gold/fixtureId（供 suite_eval 注册 SuiteTask）。"""
    return [
        {
            "taskId": "mm-%s" % fixtureId.removeprefix("mm"),
            "prompt": fixturePrompt(fixtureId),
            "gold": text,
            "fixtureId": fixtureId,
            "modality": "image",
        }
        for fixtureId, text in IMAGE_FIXTURES
    ]


def multimodalAudioTaskSpecs() -> List[Dict[str, str]]:
    """音频任务规格：id/prompt/gold/fixtureId（纯音音名识别）。"""
    return [
        {
            "taskId": "au-%s" % fixtureId.removeprefix("au"),
            "prompt": audioFixturePrompt(fixtureId),
            "gold": note,
            "fixtureId": fixtureId,
            "modality": "audio",
        }
        for fixtureId, note in AUDIO_FIXTURES
    ]


def multimodalSpeechTaskSpecs() -> List[Dict[str, str]]:
    """语音任务规格：id/prompt/gold/fixtureId（本地 TTS→Whisper 英文转写）。"""
    return [
        {
            "taskId": "sp-%s" % fixtureId.removeprefix("sp"),
            "prompt": speechFixturePrompt(fixtureId),
            "gold": text,
            "fixtureId": fixtureId,
            "modality": "speech",
        }
        for fixtureId, text in SPEECH_FIXTURES
    ]


class MultimodalImageExecutor:
    """题面 → PNG → 本地 OCR 优先；OCR 空/失败回落 LLMRouter 视觉模型。"""

    def __init__(
        self,
        recognize: Optional[Callable[[bytes], str]] = None,
        fallback: Optional[Callable[[str, bytes], str]] = None,
    ):
        self._recognize = recognize
        self._fallback = fallback

    def answer(self, prompt: str) -> str:
        fixtureId = fixtureIdFromPrompt(prompt)
        image = renderFixtureImage(fixtureId)
        if self._recognize is not None:
            return str(self._recognize(image) or "")
        try:
            text, confidence = ocrImageText(image)
            if text and confidence >= 0.35:
                return text
        except Exception as exc:  # noqa: BLE001 - OCR 故障走视觉模型兜底
            logger.debug("OCR 失败，走视觉模型兜底: %s", exc)
        question = _FIXTURE_MARKER.sub("", str(prompt or "")).strip()
        if self._fallback is not None:
            return str(self._fallback(question, image) or "")
        from neurova.benchmark.multimodal_vqa import askVisionModel

        return askVisionModel(question, image)


class MultimodalAudioExecutor:
    """题面 → audio fixture → WAV → FFT 音名；recognize 可注入测试替身。"""

    def __init__(self, recognize: Optional[Callable[[bytes], str]] = None):
        self._recognize = recognize

    def answer(self, prompt: str) -> str:
        fixtureId = audioFixtureIdFromPrompt(prompt)
        audio = renderFixtureAudio(fixtureId)
        if self._recognize is not None:
            return str(self._recognize(audio) or "")
        return recognizeToneNote(audio)


class MultimodalSpeechExecutor:
    """题面 → speech fixture → WAV（TTS）→ 英文转写；recognize 可注入替身。"""

    def __init__(
        self,
        recognize: Optional[Callable[[bytes], str]] = None,
        synthesize: Optional[Callable[[str], bytes]] = None,
    ):
        self._recognize = recognize
        self._synthesize = synthesize

    def answer(self, prompt: str) -> str:
        fixtureId = speechFixtureIdFromPrompt(prompt)
        if self._synthesize is not None:
            audio = self._synthesize(fixtureId)
        else:
            audio = renderFixtureSpeech(fixtureId)
        if self._recognize is not None:
            return str(self._recognize(audio) or "")
        return transcribeSpeech(audio)


def multimodalAnswerFn() -> Optional[Callable[[str], str]]:
    """端点用执行器入口；按题面标记分发图像/音频/语音/VQA，全不可用返回 None。"""
    from neurova.benchmark.multimodal_vqa import (
        MultimodalVqaExecutor,
        multimodalVqaExecutorAvailable,
    )

    imageOk = multimodalExecutorAvailable()
    audioOk = multimodalAudioExecutorAvailable()
    speechOk = multimodalSpeechExecutorAvailable()
    vqaOk = multimodalVqaExecutorAvailable()
    if not imageOk and not audioOk and not speechOk and not vqaOk:
        return None
    imageExecutor = MultimodalImageExecutor() if imageOk else None
    audioExecutor = MultimodalAudioExecutor() if audioOk else None
    speechExecutor = MultimodalSpeechExecutor() if speechOk else None
    vqaExecutor = MultimodalVqaExecutor() if vqaOk else None

    def _answer(prompt: str) -> str:
        text = str(prompt or "")
        if "[vqa:" in text:
            if vqaExecutor is None:
                raise RuntimeError("vqa_executor_unavailable")
            return vqaExecutor.answer(text)
        if "[speech:" in text:
            if speechExecutor is None:
                raise RuntimeError("speech_executor_unavailable")
            return speechExecutor.answer(text)
        if "[audio:" in text:
            if audioExecutor is None:
                raise RuntimeError("audio_executor_unavailable")
            return audioExecutor.answer(text)
        if imageExecutor is None:
            raise RuntimeError("image_executor_unavailable")
        return imageExecutor.answer(text)

    return _answer
