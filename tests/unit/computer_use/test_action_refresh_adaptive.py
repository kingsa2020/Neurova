# -*- coding: utf-8 -*-
"""AS-E2：慢模补拍去阻塞/自适应（基线差分早退，保留同步事件顺序）。

病根：`_emit_action_refreshed_screenshot` 在工具返回路径上固定
`await asyncio.sleep(ACTION_REFRESH_DELAY_SECONDS)`（500ms）后才抓一帧；
画面在 ~80–120ms 已刷新时仍白等剩余 400ms。

本片引入：
- `evidence_frames.framesDifferNormalized`：跨尺寸/格式帧归一化差分
  （补拍基线可为全尺寸 PNG，候选是降档 JPEG1600，尺寸不同不能直接
  复用 `framesDiffer` 的「尺寸不同=变化」语义）；
- `action_refresh`：会话最近一张已发截图基线（有界 LRU）+ 自适应等待
  `waitForActionRefresh`（首探 ~80ms，变化即返回；未变化/不可判定轮询到
  既有 500ms 上限后抓末帧；无基线保持存量固定等待语义）。
"""
from __future__ import annotations

import asyncio
import base64
import io

import pytest
from PIL import Image

from neurova.computer_use import action_refresh, evidence_frames
from neurova.tool_executor import ToolExecutor


def _encode(fmt: str, size=(320, 180), color=(120, 120, 120), **kw) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt, **kw)
    return buf.getvalue()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest.fixture(autouse=True)
def _resetShots():
    action_refresh.resetActionRefreshForTest()
    yield
    action_refresh.resetActionRefreshForTest()


class TestFramesDifferNormalized:
    def testScaledAndFormatDifferentSameContentIsStable(self):
        baseline = _encode("PNG", size=(320, 180), color=(120, 120, 120))
        candidate = _encode("JPEG", size=(256, 144), color=(120, 120, 120), quality=60)
        assert evidence_frames.framesDifferNormalized(baseline, candidate) is False

    def testScaledFramesChangedContentIsChanged(self):
        baseline = _encode("PNG", size=(320, 180), color=(10, 10, 10))
        changed = Image.new("RGB", (256, 144), (10, 10, 10))
        changed.paste((240, 240, 240), (0, 0, 128, 144))
        buf = io.BytesIO()
        changed.save(buf, format="JPEG", quality=60)
        assert evidence_frames.framesDifferNormalized(baseline, buf.getvalue()) is True

    def testMissingOrBrokenFramesReturnNone(self):
        valid = _encode("PNG")
        assert evidence_frames.framesDifferNormalized(None, valid) is None
        assert evidence_frames.framesDifferNormalized(valid, None) is None
        assert evidence_frames.framesDifferNormalized(valid, b"not-an-image") is None

    def testLegacyFramesDifferStillTreatsSizeMismatchAsChanged(self):
        """旧 framesDiffer 契约不变：尺寸变化本身即画面变化（窗口开合/缩放）。"""
        baseline = _encode("PNG", size=(320, 180))
        candidate = _encode("PNG", size=(160, 90))
        assert evidence_frames.framesDiffer(baseline, candidate) is True


class TestActionRefreshBaselineCache:
    def testRememberAndReadLastShot(self):
        shot = _encode("PNG", size=(32, 18))
        assert action_refresh.rememberEmittedShot("sess-a", _b64(shot)) is True
        assert action_refresh.lastEmittedShot("sess-a") == shot

    def testLatestShotOverwritesPrevious(self):
        first = _encode("PNG", size=(32, 18), color=(0, 0, 0))
        second = _encode("PNG", size=(32, 18), color=(255, 255, 255))
        action_refresh.rememberEmittedShot("sess-a", _b64(first))
        action_refresh.rememberEmittedShot("sess-a", _b64(second))
        assert action_refresh.lastEmittedShot("sess-a") == second

    def testInvalidOrEmptyShotLeavesPreviousIntact(self):
        shot = _encode("PNG", size=(32, 18))
        action_refresh.rememberEmittedShot("sess-a", _b64(shot))
        assert action_refresh.rememberEmittedShot("sess-a", "not-base64!!!") is False
        assert action_refresh.rememberEmittedShot("sess-a", "") is False
        assert action_refresh.rememberEmittedShot("", _b64(shot)) is False
        assert action_refresh.lastEmittedShot("sess-a") == shot

    def testDataUrlPrefixAccepted(self):
        shot = _encode("PNG", size=(32, 18))
        assert action_refresh.rememberEmittedShot(
            "sess-a", "data:image/png;base64," + _b64(shot)
        ) is True
        assert action_refresh.lastEmittedShot("sess-a") == shot

    def testTrackedSessionsAreBounded(self):
        shot = _encode("PNG", size=(16, 16))
        limit = action_refresh.MAX_TRACKED_SESSIONS
        for index in range(limit + 1):
            action_refresh.rememberEmittedShot(f"sess-{index}", _b64(shot))
        assert action_refresh.lastEmittedShot("sess-0") is None, "超出上限应淘汰最旧会话"
        assert action_refresh.lastEmittedShot(f"sess-{limit}") == shot


class TestWaitForActionRefresh:
    @pytest.mark.asyncio
    async def testReturnsEarlyWhenChangedAtFirstProbe(self):
        clock = [0.0]
        sleeps = []
        calls = {"n": 0}

        async def sleepFn(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        async def toThreadFn(fn):
            return fn()

        def capture():
            calls["n"] += 1
            return b"changed-frame"

        result = await action_refresh.waitForActionRefresh(
            b"baseline-frame",
            capture,
            delaySeconds=0.5,
            probeSeconds=0.08,
            pollSeconds=0.1,
            differFn=lambda baseline, candidate: baseline != candidate,
            sleepFn=sleepFn,
            toThreadFn=toThreadFn,
            nowFn=lambda: clock[0],
        )
        assert result == b"changed-frame"
        assert calls["n"] == 1, "首探发现变化应只抓一次并提前返回"
        assert sleeps == [0.08]

    @pytest.mark.asyncio
    async def testFallsBackToDeadlineWhenUnchanged(self):
        clock = [0.0]
        sleeps = []
        calls = {"n": 0}

        async def sleepFn(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        async def toThreadFn(fn):
            return fn()

        def capture():
            calls["n"] += 1
            return b"static-frame"

        result = await action_refresh.waitForActionRefresh(
            b"baseline-frame",
            capture,
            delaySeconds=0.5,
            probeSeconds=0.08,
            pollSeconds=0.1,
            differFn=lambda baseline, candidate: False,
            sleepFn=sleepFn,
            toThreadFn=toThreadFn,
            nowFn=lambda: clock[0],
        )
        assert result == b"static-frame"
        assert calls["n"] >= 2, "未变化到上限应再抓末帧"
        assert sum(sleeps) == pytest.approx(0.5, abs=1e-6)
        assert clock[0] == pytest.approx(0.5, abs=1e-6)

    @pytest.mark.asyncio
    async def testWithoutBaselineKeepsLegacyFixedSleep(self):
        clock = [0.0]
        sleeps = []
        calls = {"n": 0}

        async def sleepFn(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        async def toThreadFn(fn):
            return fn()

        def capture():
            calls["n"] += 1
            return b"after-frame"

        def differ(baseline, candidate):
            raise AssertionError("无基线不应走差分")

        result = await action_refresh.waitForActionRefresh(
            None,
            capture,
            delaySeconds=0.5,
            probeSeconds=0.08,
            pollSeconds=0.1,
            differFn=differ,
            sleepFn=sleepFn,
            toThreadFn=toThreadFn,
            nowFn=lambda: clock[0],
        )
        assert result == b"after-frame"
        assert sleeps == [0.5], "无基线保持存量固定等待语义"
        assert calls["n"] == 1

    @pytest.mark.asyncio
    async def testZeroDelayCapturesImmediately(self):
        sleeps = []
        calls = {"n": 0}

        async def sleepFn(seconds):
            sleeps.append(seconds)

        async def toThreadFn(fn):
            return fn()

        def capture():
            calls["n"] += 1
            return b"frame"

        result = await action_refresh.waitForActionRefresh(
            b"baseline",
            capture,
            delaySeconds=0.0,
            probeSeconds=0.08,
            pollSeconds=0.1,
            differFn=lambda baseline, candidate: True,
            sleepFn=sleepFn,
            toThreadFn=toThreadFn,
            nowFn=lambda: 0.0,
        )
        assert result == b"frame"
        assert sleeps == []
        assert calls["n"] == 1

    @pytest.mark.asyncio
    async def testCaptureFailureReturnsNone(self):
        async def sleepFn(seconds):
            return None

        async def toThreadFn(fn):
            return fn()

        result = await action_refresh.waitForActionRefresh(
            b"baseline",
            lambda: None,
            delaySeconds=0.5,
            probeSeconds=0.08,
            pollSeconds=0.1,
            differFn=lambda baseline, candidate: False,
            sleepFn=sleepFn,
            toThreadFn=toThreadFn,
            nowFn=lambda: 0.0,
        )
        assert result is None, "抓不到帧如实返回 None（不伪造、不默认成功）"

    @pytest.mark.asyncio
    async def testSleepNotAdvancingClockStillTerminatesBounded(self):
        """sleep 被替身/时钟不推进时不得无限循环（test 环境常见无操作 sleep）。"""
        calls = {"n": 0}

        async def sleepFn(seconds):
            return None

        async def toThreadFn(fn):
            return fn()

        def capture():
            calls["n"] += 1
            return b"static-frame"

        result = await action_refresh.waitForActionRefresh(
            b"baseline",
            capture,
            delaySeconds=0.5,
            probeSeconds=0.08,
            pollSeconds=0.1,
            differFn=lambda baseline, candidate: False,
            sleepFn=sleepFn,
            toThreadFn=toThreadFn,
            nowFn=lambda: 0.0,
        )
        assert result == b"static-frame"
        assert 2 <= calls["n"] <= 8


class TestAdaptiveRefreshWiring:
    @pytest.mark.asyncio
    async def testEmitterUsesRecordedBaselineAndReturnsEarly(self, monkeypatch):
        sessionId = "sess-adapt-early"
        baseline = _encode("PNG", size=(32, 18), color=(0, 0, 0))
        changed = _encode("JPEG", size=(32, 18), color=(255, 255, 255), quality=60)
        action_refresh.rememberEmittedShot(sessionId, _b64(baseline))

        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = type("AgentStub", (), {"current_session_id": sessionId})()

        emitCalls = []

        async def fakeEmit(self, tool, params, result, screenshot_base64=None, **kw):
            emitCalls.append({"tool": tool, "shot": screenshot_base64})

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)

        class ManagerStub:
            def __init__(self):
                self.calls = 0

            def screenshot(self, region=None, **kwargs):
                self.calls += 1
                return changed

        manager = ManagerStub()
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: manager)
        monkeypatch.setattr(
            "neurova.tool_layers.computer_tools.ACTION_REFRESH_DELAY_SECONDS", 0.5, raising=False
        )
        monkeypatch.setattr(action_refresh, "ACTION_REFRESH_FIRST_PROBE_SECONDS", 0.01)
        monkeypatch.setattr(action_refresh, "ACTION_REFRESH_POLL_SECONDS", 0.02)

        await inst._emit_action_refreshed_screenshot("computer_click", {}, {"success": True})

        assert manager.calls == 1, "基线差分发现变化应早退，不抓第二次"
        assert len(emitCalls) == 1
        assert emitCalls[0]["shot"] == _b64(changed)

    @pytest.mark.asyncio
    async def testEmitterFallsBackToDelayWhenUnchanged(self, monkeypatch):
        sessionId = "sess-adapt-stable"
        baseline = _encode("PNG", size=(32, 18), color=(0, 0, 0))
        action_refresh.rememberEmittedShot(sessionId, _b64(baseline))

        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = type("AgentStub", (), {"current_session_id": sessionId})()

        emitCalls = []

        async def fakeEmit(self, tool, params, result, screenshot_base64=None, **kw):
            emitCalls.append({"tool": tool, "shot": screenshot_base64})

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)

        class ManagerStub:
            def __init__(self):
                self.calls = 0

            def screenshot(self, region=None, **kwargs):
                self.calls += 1
                return baseline

        manager = ManagerStub()
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: manager)
        monkeypatch.setattr(
            "neurova.tool_layers.computer_tools.ACTION_REFRESH_DELAY_SECONDS", 0.05, raising=False
        )
        monkeypatch.setattr(action_refresh, "ACTION_REFRESH_FIRST_PROBE_SECONDS", 0.01)
        monkeypatch.setattr(action_refresh, "ACTION_REFRESH_POLL_SECONDS", 0.02)

        await inst._emit_action_refreshed_screenshot("computer_click", {}, {"success": True})

        assert manager.calls >= 2, "未变化需到既有上限再抓末帧"
        assert len(emitCalls) == 1
        assert emitCalls[0]["shot"] == _b64(baseline)

    @pytest.mark.asyncio
    async def testEmitComputerEventRecordsScreenshotAsBaseline(self, monkeypatch):
        sessionId = "sess-record-baseline"
        shot = _encode("PNG", size=(32, 18), color=(200, 20, 20))

        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = type("AgentStub", (), {"current_session_id": sessionId, "agent_id": "a"})()

        events = []

        class SyncStub:
            def register_or_create_session(self, **kwargs):
                return None

            async def broadcast_event(self, session_id, event):
                events.append((session_id, event))

        monkeypatch.setattr(
            "neurova.sync.session_sync_manager.get_session_sync_manager", lambda: SyncStub()
        )
        monkeypatch.setattr(
            "neurova.core.turn_context.offerTurnPerceptionImage",
            lambda *args, **kwargs: None,
        )

        await inst._emit_computer_event(
            "computer_screenshot", {}, {"success": True}, screenshot_base64=_b64(shot)
        )

        assert len(events) == 1, "真实事件广播已走到"
        assert action_refresh.lastEmittedShot(sessionId) == shot, (
            "已发截图必须登记为下一步动作的补拍基线"
        )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))