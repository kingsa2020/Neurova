# -*- coding: utf-8 -*-
"""A4 · 会话作用域与帧缓存：SessionScope 必填租户、有界 LRU、区域差分复用 framesDiffer。"""
from __future__ import annotations

import io

import pytest
from PIL import Image

from neurova.computer_use import evidence_frames
from neurova.computer_use import frame_cache as fc
from neurova.computer_use import frame_registry
from neurova.computer_use.scoped_state import SessionScope, currentSessionScope


def _png(color=(255, 255, 255), size=(100, 100), box=None, boxColor=(255, 0, 0)) -> bytes:
    img = Image.new("RGB", size, color)
    if box is not None:
        left, top, width, height = box
        for x in range(left, min(left + width, size[0])):
            for y in range(top, min(top + height, size[1])):
                img.putpixel((x, y), boxColor)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _reset():
    fc.resetForTest()
    frame_registry.resetForTest()
    yield
    fc.resetForTest()
    frame_registry.resetForTest()


class TestSessionScope:
    def test_requiresTenantAndSession(self):
        with pytest.raises(ValueError):
            SessionScope("", "s1")
        with pytest.raises(ValueError):
            SessionScope("t1", "")
        with pytest.raises(ValueError):
            SessionScope("   ", "s1")
        scope = SessionScope("t1", "s1")
        assert scope.tenantId == "t1" and scope.sessionKey == "s1"

    def test_currentSessionScopeBuildsFromIdentity(self, monkeypatch):
        from neurova.core import turn_context as tc

        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
        tc._session_id_var.set("s-42")
        scope = currentSessionScope()
        assert scope == SessionScope("t1", "s-42")

    def test_currentSessionScopeFailsClosedWhenMissing(self, monkeypatch):
        from neurova.core import turn_context as tc

        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "")
        tc._session_id_var.set("s-42")
        assert currentSessionScope() is None


class TestFrameCacheBounded:
    def test_rejectsBareStringScope(self):
        with pytest.raises(TypeError):
            fc.putFrame("t1:s1", _png())  # type: ignore[arg-type]

    def test_putGetLatestAndMetadata(self):
        scope = SessionScope("t1", "s1")
        png = _png()
        stored = fc.putFrame(
            scope, png, frame_id="f-a", screen_metadata={"width": 100},
            source="test",
        )
        assert stored.frame_id == "f-a" and stored.pngBytes == png
        assert stored.screen_metadata == {"width": 100}
        assert stored.source == "test"
        assert fc.getFrame(scope, "f-a").frame_id == "f-a"
        assert fc.latestFrame(scope).frame_id == "f-a"

    def test_perSessionLruEvictsLeastRecentlyUsed(self):
        scope = SessionScope("t1", "s1")
        for frame_id in ("f1", "f2", "f3"):
            fc.putFrame(scope, _png(), frame_id=frame_id)
        assert fc.getFrame(scope, "f1") is not None  # 触碰 f1 → f2 成为最旧
        fc.putFrame(scope, _png(), frame_id="f4")
        assert fc.getFrame(scope, "f2") is None
        for frame_id in ("f1", "f3", "f4"):
            assert fc.getFrame(scope, frame_id) is not None
        assert fc.MAX_FRAMES_PER_SESSION == 3

    def test_sessionCapBounded(self):
        for i in range(fc.MAX_SESSIONS + 1):
            scope = SessionScope("t1", f"s{i}")
            fc.putFrame(scope, _png(), frame_id="f1")
        assert fc.MAX_SESSIONS == 32
        assert fc.getFrame(SessionScope("t1", "s0"), "f1") is None
        assert fc.getFrame(SessionScope("t1", f"s{fc.MAX_SESSIONS}"), "f1") is not None

    def test_tenantIsolationSameSessionKey(self):
        a = SessionScope("t1", "same")
        b = SessionScope("t2", "same")
        fc.putFrame(a, _png(), frame_id="f-a")
        assert fc.getFrame(b, "f-a") is None
        assert fc.latestFrame(b) is None
        assert fc.getFrame(a, "f-a") is not None


class TestFrameDiff:
    def test_changedAndUnchangedViaFramesDiffer(self):
        scope = SessionScope("t1", "s1")
        white = _png()
        white2 = _png()
        changed = _png(box=(10, 10, 25, 25))
        fc.putFrame(scope, white, frame_id="before")
        fc.putFrame(scope, white2, frame_id="same")
        fc.putFrame(scope, changed, frame_id="after")
        assert fc.frameDiff(scope, "before", "same") is False
        assert fc.frameDiff(scope, "before", "after") is True

    def test_noneNeverTreatedAsFalse(self):
        scope = SessionScope("t1", "s1")
        assert fc.frameDiff(scope, "missing-a", "missing-b") is None
        fc.putFrame(scope, b"not-a-png", frame_id="bad-a")
        fc.putFrame(scope, b"not-a-png", frame_id="bad-b")
        assert fc.frameDiff(scope, "bad-a", "bad-b") is None

    def test_regionCropDiff(self):
        scope = SessionScope("t1", "s1")
        before = _png()
        after = _png(box=(10, 10, 20, 20))
        fc.putFrame(scope, before, frame_id="b")
        fc.putFrame(scope, after, frame_id="a")
        assert fc.frameDiff(scope, "b", "a", region=(10, 10, 20, 20)) is True
        assert fc.frameDiff(scope, "b", "a", region=(60, 60, 20, 20)) is False

    def test_cropClampsToImageBounds(self):
        png = _png(size=(50, 50))
        cropped = fc.cropPngBytes(png, (45, 45, 40, 40))
        assert cropped is not None
        img = Image.open(io.BytesIO(cropped))
        assert img.size == (5, 5)
        assert fc.cropPngBytes(b"bad", (0, 0, 10, 10)) is None


class TestCaptureAndRegistry:
    def test_captureWithIssueUsesRegistryFrameId(self):
        scope = SessionScope("t1", "s1")

        class _Mgr:
            def screenshot(self, region=None):
                return _png()

            def screen_metadata(self):
                return {"pixel_size": [100, 100], "scale": 1.0}

        frame = fc.captureFrame(scope, _Mgr(), source="observation", issue=True)
        assert frame is not None
        assert frame.frame_id == frame_registry.latestFrameId("s1")
        assert frame.screen_metadata["pixel_size"] == [100, 100]
        assert fc.getFrame(scope, frame.frame_id) is not None

    def test_captureWithoutIssueGeneratesCacheId(self):
        scope = SessionScope("t1", "s1")

        class _Mgr:
            def screenshot(self, region=None):
                return _png()

        frame = fc.captureFrame(scope, _Mgr(), source="before")
        assert frame.frame_id.startswith("cf-")
        assert frame_registry.latestFrameId("s1") == ""

    def test_captureEmptyScreenshotReturnsNone(self):
        class _Mgr:
            def screenshot(self, region=None):
                return None

        assert fc.captureFrame(SessionScope("t1", "s1"), _Mgr()) is None

    def test_settleConstantDoesNotExceedExistingRefreshDelay(self):
        from neurova.tool_layers.computer_tools import ACTION_REFRESH_DELAY_SECONDS

        assert fc.FAST_SETTLE_MS == 300
        assert fc.settleSeconds() <= ACTION_REFRESH_DELAY_SECONDS
        assert fc.settleSeconds() == pytest.approx(0.3)
