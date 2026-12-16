# -*- coding: utf-8 -*-
"""V16 多模态评测执行器（图像 OCR 确定性切片）。

不接付费模型、不造分：20 道图像题各自由确定性 fixture 渲染 PNG，再由
本地 OCR 引擎（`knowledge.ocr_engines` 单源，缺省 RapidOCR）读出文字，
判据 `exactAnswer` 得分。无可用 OCR 引擎或显式
`NEUROVA_MULTIMODAL_EXECUTOR=off` 时不注册任务库，multimodal-v1 保持
`wired=false`；运行时 OCR 失败走 suite_eval 既有 infra_answer 事实记录，
静默不造假。音频执行器不在本切片内（未注册音频题）。
"""
from __future__ import annotations

import importlib.util
import io
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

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


def renderFixtureImage(fixtureId: str) -> bytes:
    """确定性渲染黑字白底 PNG（返回字节，不落盘）。"""
    from PIL import Image, ImageDraw, ImageFont

    text = fixtureText(fixtureId)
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


class MultimodalImageExecutor:
    """题面 → fixtureId → PNG → 本地 OCR 文本；recognize 可注入测试替身。"""

    def __init__(self, recognize: Optional[Callable[[bytes], str]] = None):
        self._recognize = recognize
        self._engine: Any = None

    def _engineRecognize(self, image: bytes) -> str:
        if self._engine is None:
            from neurova.knowledge.ocr_engines import selectOcrEngine

            self._engine = selectOcrEngine()
        if not self._engine.available():
            raise RuntimeError("ocr_unavailable")
        text, _confidence, _name = self._engine.recognize(image)
        return text

    def answer(self, prompt: str) -> str:
        fixtureId = fixtureIdFromPrompt(prompt)
        image = renderFixtureImage(fixtureId)
        if self._recognize is not None:
            return str(self._recognize(image) or "")
        return self._engineRecognize(image)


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


def multimodalAnswerFn() -> Optional[Callable[[str], str]]:
    """端点用执行器入口；按题面标记分发图像/音频，全部不可用返回 None。"""
    imageOk = multimodalExecutorAvailable()
    audioOk = multimodalAudioExecutorAvailable()
    if not imageOk and not audioOk:
        return None
    imageExecutor = MultimodalImageExecutor() if imageOk else None
    audioExecutor = MultimodalAudioExecutor() if audioOk else None

    def _answer(prompt: str) -> str:
        if "[audio:" in str(prompt or ""):
            if audioExecutor is None:
                raise RuntimeError("audio_executor_unavailable")
            return audioExecutor.answer(prompt)
        if imageExecutor is None:
            raise RuntimeError("image_executor_unavailable")
        return imageExecutor.answer(prompt)

    return _answer
