# -*- coding: utf-8 -*-
"""根修 OCR 回读兜底：按需/区域裁剪/单次判定，禁逐步双次全屏 OCR。

病根（实测）：快批 type/paste 步在 UIA 读回与窗口标题证据缺失时，
`probeOcrReadback` 对 after/before 两张 1920×1080 帧各跑一次全屏 RapidOCR
（约 2.9s/次，且长文本/多行粘贴常匹配不上），3 步批因此被拖到 ~10s。

根修契约：
- 只对**短单行**目标文本启用 OCR 回读（长文本/多行跳过，不回退全屏 OCR）；
- 帧像素完全一致（changed bbox=None）直接返回 []，零 OCR；
- 仅对**变化区域**裁剪后 OCR 一次 after 帧；after 命中后用命中文本块的小区域
  裁剪 OCR before 帧，验证不是动作前已存在（不再 OCR 整张 before 帧）；
- 任一侧缺失/坏帧/引擎失败一律诚实返回 []（不伪造证据）。
"""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from PIL import Image

from neurova.computer_use import effect_check as ec
from neurova.computer_use import step_executor as se


def _image(size=(1000, 800), box=None, color=(255, 255, 255), boxColor=(0, 0, 0)) -> Image.Image:
    img = Image.new("RGB", size, color)
    if box is not None:
        left, top, width, height = box
        for x in range(left, min(left + width, size[0])):
            for y in range(top, min(top + height, size[1])):
                img.putpixel((x, y), boxColor)
    return img


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _step(action="type", text="hello"):
    return SimpleNamespace(
        action=action,
        tool="computer_type" if action == "type" else "computer_paste",
        params={"text": text},
    )


class TestProbeOcrReadbackBounds:
    def testLongOrMultilineTextSkipsOcrWithoutCallingEngine(self, monkeypatch):
        calls = []

        def fakeOcr(png):
            calls.append(Image.open(io.BytesIO(png)).size)
            return {"text": "x", "blocks": []}

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeOcr)
        before = _png(_image())
        after = _png(_image(box=(200, 100, 200, 120)))
        for text in ("x" * 250, "line one\nline two", "行一\r\n行二"):
            assert ec.probeOcrReadback(_step(text=text), after, before) == []
        assert calls == [], "长文本/多行不得触发全屏 OCR 回读"

    def testIdenticalFramesSkipOcr(self, monkeypatch):
        calls = []

        def fakeOcr(png):
            calls.append(Image.open(io.BytesIO(png)).size)
            return {
                "text": "hello",
                "blocks": [{"text": "hello", "bbox": [10, 10, 60, 20], "confidence": 0.9}],
            }

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeOcr)
        same = _png(_image(box=(200, 100, 200, 120)))
        assert ec.probeOcrReadback(_step(), same, same) == []
        assert calls == [], "前后帧像素一致直接判无变化，零 OCR"

    def testShortTextCropsToChangedRegionAndChecksBeforeByMatchBlock(self, monkeypatch):
        calls = []

        def fakeOcr(png):
            size = Image.open(io.BytesIO(png)).size
            calls.append(size)
            if len(calls) == 1:
                return {
                    "text": "hello",
                    "blocks": [{"text": "hello", "bbox": [8, 8, 60, 20], "confidence": 0.9}],
                }
            return {"text": "", "blocks": []}

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeOcr)
        before = _png(_image())
        after = _png(_image(box=(200, 100, 200, 120)))
        assert ec.probeOcrReadback(_step(), after, before) == ["value_readback"]
        assert len(calls) == 2
        assert calls[0][0] < 500 and calls[0][1] < 500, (
            f"after 帧只应 OCR 变化区域裁剪图，不应是全屏 1000×800：{calls[0]}"
        )
        assert calls[1][0] < calls[0][0] and calls[1][1] < calls[0][1], (
            "before 侧只应 OCR 命中文本块的小区域，不应重复整张裁剪图："
            f"{calls[1]} vs {calls[0]}"
        )

    def testExistingTextInBeforeIsNotConfirmed(self, monkeypatch):
        calls = []

        def fakeOcr(png):
            calls.append(Image.open(io.BytesIO(png)).size)
            return {
                "text": "hello",
                "blocks": [{"text": "hello", "bbox": [8, 8, 60, 20], "confidence": 0.9}],
            }

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeOcr)
        before = _png(_image(box=(200, 100, 200, 120)))
        after = _png(_image(box=(200, 100, 220, 140)))
        assert ec.probeOcrReadback(_step(), after, before) == []
        assert len(calls) == 2
        assert calls[1][0] < 500 and calls[1][1] < 500

    def testBrokenBeforeFrameIsNotTreatedAsAbsent(self, monkeypatch):
        calls = []

        def fakeOcr(png):
            calls.append(Image.open(io.BytesIO(png)).size)
            return {
                "text": "hello",
                "blocks": [{"text": "hello", "bbox": [8, 8, 60, 20], "confidence": 0.9}],
            }

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeOcr)
        after = _png(_image(box=(200, 100, 200, 120)))
        assert ec.probeOcrReadback(_step(), after, b"not-a-frame") == []
        assert calls == [], "before 坏帧无法验证动作前不在场，不得伪造证据（也不得白跑 OCR）"

    def testAfterWithoutTargetReturnsEmptyAfterSingleCroppedOcr(self, monkeypatch):
        calls = []

        def fakeOcr(png):
            calls.append(Image.open(io.BytesIO(png)).size)
            return {"text": "unrelated", "blocks": [{"text": "unrelated", "bbox": [0, 0, 20, 10]}]}

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeOcr)
        before = _png(_image())
        after = _png(_image(box=(200, 100, 200, 120)))
        assert ec.probeOcrReadback(_step(), after, before) == []
        assert len(calls) == 1, "after 未命中目标文本不得再 OCR before"
        assert calls[0][0] < 500

    def testRegionArgumentConstrainsOcrWindow(self, monkeypatch):
        calls = []

        def fakeOcr(png):
            calls.append(Image.open(io.BytesIO(png)).size)
            return {"text": "", "blocks": []}

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeOcr)
        before = _png(_image())
        after = _png(_image(box=(200, 100, 200, 120)))
        # 显式 region 与变化区不相交 → 不 OCR
        assert ec.probeOcrReadback(_step(), after, before, region=(700, 500, 100, 100)) == []
        assert calls == []


class TestSemanticProbeSkipsLongPasteOcr:
    def testBuildSemanticProbeSkipsLongMultilinePasteOcr(self, monkeypatch):
        calls = []

        def fakeOcr(png):
            calls.append(Image.open(io.BytesIO(png)).size)
            return {"text": "x", "blocks": []}

        monkeypatch.setattr("neurova.computer_use.screen_ocr.recognizeScreen", fakeOcr)
        monkeypatch.setattr(ec, "readFocusedEditableValue", lambda: None)
        longText = "\n".join(f"AS E3 STEP {i} LINE alpha beta gamma delta" for i in range(12))
        step = _step(action="paste", text=longText)
        activity = SimpleNamespace(foregroundWindowTitle=lambda: "Same Title")
        before = _png(_image())
        after = _png(_image(box=(100, 100, 500, 300)))
        probe = se._buildSemanticProbe(before, after, None, "Same Title", activity)
        assert probe(step, {}) == []
        assert calls == [], "长粘贴步不得因 UIA 读回缺失触发 OCR 回读"
