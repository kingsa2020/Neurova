# -*- coding: utf-8 -*-
"""FunASR 批式转写文本归一化（中文逐字空格收敛）。

根因：FunASR seaco_paraformer 的 generate 带 timestamp 时走
`sentence_postprocess(token, timestamp)`，该分支以 `" ".join(...)` 拼 token，
中文被拼成「你 好 请 用 …」。FunASREngine 的输出契约应为自然中文排版：

- 相邻汉字 / 汉字与中文标点 / 汉字与数字之间的空格删除
- 英文单词之间的空格保留（`hello world` 不变）
"""

import asyncio
import io
import struct
import sys
import types
import wave

import pytest


def _wavSilenceBytes(seconds: float = 0.2) -> bytes:
    """0.2s 16kHz 单声道静音 WAV（过 _load_audio，不依赖真实语音）。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", 0) for _ in range(int(16000 * seconds))))
    return buf.getvalue()


def _transcribeWithRawText(monkeypatch, rawText: str) -> str:
    """经公开 transcribe 路径返回 FunASR 原始 text 的归一化结果。"""
    fake = types.ModuleType("funasr")

    class FakeAutoModel:
        def __init__(self, **kwargs):
            pass

        def generate(self, input=None, batch_size_s=None, **kw):
            return [{"text": rawText, "timestamp": [[0, 10]]}]

    fake.AutoModel = FakeAutoModel
    monkeypatch.setitem(sys.modules, "funasr", fake)

    from neurova.asr.funasr_engine import FunASREngine

    eng = FunASREngine(model_dir="models/asr/funasr", device="cpu")
    assert asyncio.run(eng.initialize()) is True
    result = asyncio.run(eng.transcribe(_wavSilenceBytes(), language="zh"))
    assert result.get("error") is None
    return result["text"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("你 好 请 用 一 句 话 介 绍 你 自 己", "你好请用一句话介绍你自己"),
        ("你 好 hello world 世 界", "你好 hello world 世界"),
        ("hello this is a voice loop test", "hello this is a voice loop test"),
        ("你 好 ， 世 界 ！", "你好，世界！"),
        ("第 3 章 共 12 页", "第3章共12页"),
        ("我 用 Python 写 代 码", "我用 Python 写代码"),
    ],
)
def testFunasrTranscribeNormalizesCjkTokenSpaces(monkeypatch, raw, expected):
    assert _transcribeWithRawText(monkeypatch, raw) == expected


def testFunasrTranscribeKeepsEmptyTextEmpty(monkeypatch):
    assert _transcribeWithRawText(monkeypatch, "") == ""
