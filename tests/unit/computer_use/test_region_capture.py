# -*- coding: utf-8 -*-
"""J5 截图/OCR 区域（region）契约。

锁定：
- region 坐标空间 = 截图像素（相对虚拟屏左上角），与 computer_click 输入一致；
- Pillow all_screens=True 时 bbox 需加虚拟屏 origin（源码口径）；
- OCR 区域裁剪后 bbox 统一回加 region 偏移（截图像素绝对坐标）；
- 越界/零面积 region 显式拒绝，不静默拍别处。
"""
from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

import pytest
from PIL import Image


def _png(width: int = 100, height: int = 100) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


class TestScreenshotRegion:
    def test_manager_all_screens_region_adds_virtual_origin(self, monkeypatch):
        from neurova.computer_use import ComputerUseManager

        captured = {}

        def fake_grab(**kwargs):
            captured.update(kwargs)
            return Image.new("RGB", (50, 40))

        monkeypatch.setattr("PIL.ImageGrab.grab", fake_grab)
        manager = object.__new__(ComputerUseManager)
        monkeypatch.setattr(
            manager, "_get_virtual_screen_metrics", lambda: (-1920, 0, 3840, 1080)
        )
        png = manager.screenshot((10, 20, 50, 40), all_screens=True)
        assert png
        assert captured["all_screens"] is True
        assert captured["bbox"] == (-1910, 20, -1860, 60)

    def test_screenshot_tool_echoes_region(self, monkeypatch):
        from neurova.tool_layers.computer_tools import ComputerToolsMixin

        calls = []

        class FakeManager:
            def screenshot(self, region=None, **kwargs):
                calls.append((region, kwargs))
                return _png()

            def screen_metadata(self):
                return {"pixel_size": (100, 100), "virtual_origin": (0, 0), "scale": 1.0}

            def stallObserve(self, png):
                return None

        monkeypatch.setattr(
            "neurova.computer_use.get_computer_use_manager", lambda: FakeManager()
        )

        class Dummy(ComputerToolsMixin):
            async def _emit_computer_event(self, *args, **kwargs):
                return None

        result = asyncio.run(
            Dummy()._execute_computer_screenshot(
                {"region": {"x": 10, "y": 20, "width": 50, "height": 40}}
            )
        )
        assert result["success"] is True
        assert result["region"] == {"x": 10, "y": 20, "width": 50, "height": 40}
        assert calls[0][0] == (10, 20, 50, 40)
        assert calls[0][1].get("all_screens") is True

    def test_invalid_region_rejected(self):
        from neurova.tool_layers.computer_tools import ComputerToolsMixin

        class Dummy(ComputerToolsMixin):
            async def _emit_computer_event(self, *args, **kwargs):
                return None

        result = asyncio.run(
            Dummy()._execute_computer_screenshot(
                {"region": {"x": 0, "y": 0, "width": 0, "height": 40}}
            )
        )
        assert result["success"] is False
        assert result["code"] == "missing_params"


class TestOcrRegion:
    def test_read_text_offsets_bboxes_and_echoes_region(self, monkeypatch):
        from neurova.tool_layers import computer_ocr_tools

        seen = []

        class Dummy(computer_ocr_tools.ComputerOcrToolsMixin):
            async def _emit_computer_event(self, *args, **kwargs):
                return None

        async def fake_frame(self, region=None):
            seen.append(region)
            return {
                "engine": "fake",
                "text": "hello",
                "blocks": [{"text": "hello", "bbox": (2, 3, 20, 10), "confidence": 0.9}],
                "confidence": 0.9,
                "width": 50,
                "height": 40,
                "region": {"x": 10, "y": 20, "width": 50, "height": 40},
                "space": "screenshot_pixels_absolute",
            }

        monkeypatch.setattr(Dummy, "_ocrFrame", fake_frame, raising=False)
        result = asyncio.run(
            Dummy()._execute_computer_read_text(
                {"region": {"x": 10, "y": 20, "width": 50, "height": 40}}
            )
        )
        assert seen == [(10, 20, 50, 40)]
        # 偏移由真实 _ocrFrame 负责（见 test_ocr_frame_crops_and_offsets）；
        # 本用例锁定执行体把 region 透传给 _ocrFrame 并回显。
        assert result["blocks"][0]["bbox"] == (2, 3, 20, 10)
        assert result["region"] == {"x": 10, "y": 20, "width": 50, "height": 40}

    def test_ocr_frame_crops_and_offsets(self, monkeypatch):
        from neurova.tool_layers import computer_ocr_tools

        class Dummy(computer_ocr_tools.ComputerOcrToolsMixin):
            pass

        class FakeManager:
            def screenshot(self, region=None, **kwargs):
                assert region == (10, 20, 50, 40)
                assert kwargs.get("all_screens") is True
                return _png(50, 40)

        monkeypatch.setattr(
            "neurova.computer_use.get_computer_use_manager", lambda: FakeManager()
        )
        monkeypatch.setattr(
            computer_ocr_tools.screen_ocr,
            "recognizeScreen",
            lambda png: {
                "engine": "fake",
                "text": "x",
                "blocks": [{"text": "x", "bbox": (1, 2, 5, 6), "confidence": 1.0}],
                "confidence": 1.0,
                "width": 50,
                "height": 40,
            },
        )
        frame = asyncio.run(Dummy()._ocrFrame((10, 20, 50, 40)))
        # bbox=[left,top,width,height]：只加 left/top
        assert frame["blocks"][0]["bbox"] == (11, 22, 5, 6)
        assert frame["region"] == {"x": 10, "y": 20, "width": 50, "height": 40}
