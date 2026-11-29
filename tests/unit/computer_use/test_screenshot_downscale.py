# -*- coding: utf-8 -*-
"""E1-0（reference_ag 加固批）：screenshot 降载参数（JPEG/降采样）。

验收（计划 §4 E1-0）：`ComputerUseManager.screenshot` 增可选 jpeg_quality/
max_edge 参数——缺省 None 行为逐字节不变（PNG 全虚拟屏原尺寸）；补拍路径
（面板是"看变化"不是"看细节"）传降档参数。区域路径语义不变。
"""

import io

import pytest
from PIL import Image


def _bigPng(width=2000, height=1000):
    img = Image.new("RGB", (width, height), (120, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeGrab:
    """替身 ImageGrab.grab：返回预合成大图（记录调用形态）。"""

    def __init__(self, png_bytes):
        self._png = png_bytes
        self.calls = []

    def __call__(self, *args, **kwargs):
        # 兼容位置参：生产代码 ImageGrab.grab(region) 把 region 作为首位置参传
        self.calls.append({
            "all_screens": kwargs.get("all_screens", False),
            "region": kwargs.get("region", args[0] if args else None),
        })
        return Image.open(io.BytesIO(self._png))


@pytest.fixture
def manager(monkeypatch):
    from neurova.computer_use import ComputerUseManager

    mgr = ComputerUseManager.__new__(ComputerUseManager)
    fake = _FakeGrab(_bigPng())
    monkeypatch.setattr("PIL.ImageGrab.grab", fake)
    mgr._fakeGrab = fake
    return mgr


class TestScreenshotDefaults:
    def test_default_png_unchanged(self, manager):
        """缺省参数：PNG、原尺寸——存量行为逐字节级不变（只差压缩确定性）。"""
        data = manager.screenshot()
        assert data is not None
        img = Image.open(io.BytesIO(data))
        assert img.format == "PNG"
        assert img.size == (2000, 1000)
        assert manager._fakeGrab.calls[0]["all_screens"] is True

    def test_region_semantics_unchanged(self, manager):
        """region 路径：仍走 ImageGrab.grab(region)（不缩不转）。"""
        manager.screenshot(region=(0, 0, 100, 80))
        assert manager._fakeGrab.calls[0]["region"] == (0, 0, 100, 80)
        img = Image.open(io.BytesIO(manager.screenshot(region=(0, 0, 100, 80))))
        assert img.format == "PNG"


class TestDownscaleParams:
    def test_jpeg_quality(self, manager):
        data = manager.screenshot(jpeg_quality=60)
        img = Image.open(io.BytesIO(data))
        assert img.format == "JPEG", img.format

    def test_max_edge_scales_down_only(self, manager):
        data = manager.screenshot(max_edge=1000)
        img = Image.open(io.BytesIO(data))
        # 长边 2000 → 1000，比例保持（1000×500）
        assert img.size == (1000, 500), img.size

    def test_max_edge_never_upscales(self, manager):
        """长边小于 max_edge：保持原尺寸（只缩不放大）。"""
        small = _FakeGrab(_bigPng(800, 600))
        from PIL import ImageGrab as _IG

        orig = _IG.grab
        _IG.grab = small
        try:
            data = manager.screenshot(max_edge=2000)
        finally:
            _IG.grab = orig
        img = Image.open(io.BytesIO(data))
        assert img.size == (800, 600), img.size

    def test_jpeg_plus_max_edge(self, manager):
        data = manager.screenshot(jpeg_quality=50, max_edge=800)
        img = Image.open(io.BytesIO(data))
        assert img.format == "JPEG"
        assert img.size == (800, 400), img.size
