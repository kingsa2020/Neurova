# -*- coding: utf-8 -*-
"""AS-E3：快批 settle 自适应 + 批末复用（替代每步 300ms 固定 sleep）。

病根（实测）：`step_executor` 每步固定 `await asyncio.sleep(settleSeconds())`
（=300ms）后再抓后帧；批末 `_offerFreshFrame` 再睡 300ms 并重抓一帧——3 步批
光固定等待 1.2s + 抓帧 ~340ms。实际 UI 通常 <100ms 就出画。

本片引入：
- `frame_cache.waitForStepSettle`：动作后按画面变化自适应等待（先等最小渲染
  窗口再抓帧差分；已变化即返回；无变化/不可判定等到 settle 上限返回末帧）；
- `frame_cache.waitForFrameStable`：批末以末步后帧为基线，立即抓一帧，稳定
  （与基线无变化）即返回，避免固定 300ms 睡 + 重抓；
- `frame_cache.issueFrameFromBytes`：把已抓像素签发为 frame_id（免再重抓）。
"""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from PIL import Image

from neurova.computer_use import action_result as ar
from neurova.computer_use import frame_cache as fc
from neurova.computer_use import frame_registry
from neurova.computer_use.scoped_state import SessionScope


def _png(color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, format="PNG")
    return buf.getvalue()


class TestWaitForStepSettle:
    def testReturnsEarlyWhenChanged(self):
        clock = [0.0]
        sleeps = []

        def sleepFn(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        calls = {"n": 0}

        def capture():
            calls["n"] += 1
            return b"after-frame"

        result = fc.waitForStepSettle(
            b"before-frame",
            capture,
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
            differFn=lambda before, after: True,
        )
        assert result == b"after-frame"
        assert sleeps == [0.05], "变化即提前返回：只应等一个最小渲染窗口"
        assert calls["n"] == 1
        assert clock[0] == pytest.approx(0.05)

    def testWaitsToCapWhenUnchanged(self):
        clock = [0.0]
        sleeps = []

        def sleepFn(seconds):
            sleeps.append(float(seconds))
            clock[0] += float(seconds)

        calls = {"n": 0}

        def capture():
            calls["n"] += 1
            return f"frame-{calls['n']}".encode()

        result = fc.waitForStepSettle(
            b"before-frame",
            capture,
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
            differFn=lambda before, after: False,
        )
        assert result == b"frame-2" or result == f"frame-{calls['n']}".encode()
        assert calls["n"] >= 2, "未变化应继续轮询到上限，而非只抓一次"
        assert clock[0] <= 0.3 + 1e-6
        assert sum(sleeps) <= 0.3 + 1e-6

    def testReturnsNoneWhenCaptureFails(self):
        clock = [0.0]

        def sleepFn(seconds):
            clock[0] += float(seconds)

        result = fc.waitForStepSettle(
            b"before-frame",
            lambda: None,
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
            differFn=lambda before, after: False,
        )
        assert result is None

    def testWithoutBaselineKeepsFixedDelay(self):
        clock = [0.0]
        sleeps = []

        def sleepFn(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        result = fc.waitForStepSettle(
            None,
            lambda: b"after-frame",
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
            differFn=lambda before, after: True,
        )
        assert result == b"after-frame"
        assert sleeps == [0.3], "无动作前帧时保持存量固定等待语义"


class TestWaitForFrameStable:
    def testReturnsImmediatelyWhenAlreadyStable(self):
        clock = [0.0]
        sleeps = []

        def sleepFn(seconds):
            sleeps.append(float(seconds))
            clock[0] += float(seconds)

        calls = {"n": 0}

        def capture():
            calls["n"] += 1
            return b"current-frame"

        result = fc.waitForFrameStable(
            b"last-after-frame",
            capture,
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
            differFn=lambda baseline, candidate: False,
        )
        assert result == b"current-frame"
        assert sleeps == [], "已稳定不得再睡 300ms"
        assert calls["n"] == 1

    def testPollsUntilStable(self):
        clock = [0.0]
        sleeps = []

        def sleepFn(seconds):
            sleeps.append(round(float(seconds), 3))
            clock[0] += float(seconds)

        frames = [b"mid-animation", b"stable-final"]
        calls = {"n": 0}

        def capture():
            calls["n"] += 1
            return frames[min(calls["n"] - 1, len(frames) - 1)]

        def differ(a, b):
            return a != b  # 与 framesDiffer 同向：True=有变化，False=已稳定

        result = fc.waitForFrameStable(
            b"last-after-frame",
            capture,
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
            differFn=differ,
        )
        # 第 1 帧 mid-animation 与基线不同 → 继续；第 2 帧 stable-final 与
        # 前帧不同也继续，第 3 帧重复 stable-final 才稳定。
        assert calls["n"] >= 2
        assert result == b"stable-final"
        assert sleeps and clock[0] <= 0.3 + 1e-6

    def testTimesOutReturningLastFrame(self):
        clock = [0.0]
        sleeps = []

        def sleepFn(seconds):
            sleeps.append(float(seconds))
            clock[0] += float(seconds)

        calls = {"n": 0}

        def capture():
            calls["n"] += 1
            return f"changing-{calls['n']}".encode()

        last = fc.waitForFrameStable(
            b"last-after-frame",
            capture,
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
            differFn=lambda a, b: True,
        )
        assert last == f"changing-{calls['n']}".encode()
        assert clock[0] <= 0.3 + 1e-6


class TestIssueFrameFromBytes:
    def setup_method(self):
        fc.resetForTest()
        frame_registry.resetForTest()

    def teardown_method(self):
        fc.resetForTest()
        frame_registry.resetForTest()

    def testIssuesRegistryFrameIdAndStoresPixels(self):
        class _Mgr:
            def screenshot(self, region=None):
                return _png((1, 2, 3))

            def screen_metadata(self):
                return {"pixel_size": [16, 16], "scale": 1.0}

        scope = SessionScope("t1", "s1")
        png = _png((10, 20, 30))
        frame = fc.issueFrameFromBytes(scope, _Mgr(), png, source="fast_batch")
        assert frame is not None
        assert frame.frame_id == frame_registry.latestFrameId("s1")
        stored = fc.getFrame(scope, frame.frame_id)
        assert stored is not None and stored.pngBytes == png
        assert frame.source == "fast_batch"

    def testEmptyBytesReturnsNone(self):
        scope = SessionScope("t1", "s1")
        assert fc.issueFrameFromBytes(scope, object(), b"") is None


class TestRunFastPlanUsesAdaptiveSettleAndReuse:
    @pytest.mark.asyncio
    async def testCallsAdaptiveSettleAndReusesLastAfterFrameAtBatchEnd(self, monkeypatch):
        from neurova.computer_use import desktop_authorizer as da
        from neurova.computer_use import step_executor as se
        from neurova.computer_use.fast_batch import FastPlan, FastStep
        from neurova.computer_use.mode_resolver import ComputerUseModeDecision
        from neurova.core import turn_context as tc

        monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "on")
        monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "on")
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
        monkeypatch.setattr("neurova.computer_use.user_activity.lastInputAgeSeconds", lambda **kw: 999.0)
        monkeypatch.setattr("neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Idle")

        class _Auth:
            requires_sandbox = False
            auth_id = "auth-1"

        monkeypatch.setattr(da, "consumeAuthorization", lambda digest, **kw: _Auth())
        monkeypatch.setattr(da, "isIssuedAuthorization", lambda authId: True)
        monkeypatch.setattr(da, "authorizationDigest", lambda authId: plan.digest)

        beforePng = _png((1, 1, 1))
        afterPng = _png((2, 2, 2))
        freshPng = _png((3, 3, 3))

        class _Mgr:
            def screenshot(self, region=None, **kw):
                return beforePng

            def screen_metadata(self):
                return {"pixel_size": [16, 16], "scale": 1.0}

        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: _Mgr())

        settleCalls = []
        stableCalls = []

        def fakeWaitStep(beforeBytes, capture, **kw):
            settleCalls.append(beforeBytes)
            return afterPng

        def fakeWaitStable(baseline, capture, **kw):
            stableCalls.append(baseline)
            return freshPng

        monkeypatch.setattr(fc, "waitForStepSettle", fakeWaitStep)
        monkeypatch.setattr(fc, "waitForFrameStable", fakeWaitStable)
        monkeypatch.setattr(fc, "issueFrameFromBytes",
                            lambda scope, manager, png, source="": fc.putFrame(
                                scope, png, source=source))

        class _Executor:
            def __init__(self):
                self._builtin_dispatch = {"computer_click": "_execute_computer_click"}

            async def _execute_computer_click(self, params):
                return {
                    "success": True,
                    "action_result": ar.build(
                        "global_input", "unverifiable", delivery="foreground",
                        evidence=None, retry="reobserve",
                    ),
                }

        step = FastStep(
            index=0, role="anchor", action="click", tool="computer_click",
            params={"x": 1, "y": 2}, action_class="pointer", requires_frame=False,
        )
        plan = FastPlan(frame_id="f-1", anchor=step, followups=(), digest="d" * 12,
                        max_followups=7)
        decision = ComputerUseModeDecision(
            mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
            profile={"model": "m-vision", "vision": True},
            fast_actions=("click",), max_followups=7, allow_coords=True,
        )
        tc.resetTurnPerceptionImage()
        out = await se.runFastPlan(
            _Executor(), plan, decision=decision, tenantId="t1", sessionKey="s1"
        )
        assert settleCalls == [beforePng], "每步抓后帧应走自适应 waitForStepSettle"
        assert stableCalls == [afterPng], "批末新鲜帧应以末步后帧为基线走稳定等待（免固定 300ms）"
        assert out["executed_steps"] == 1
        assert out["fresh_frame_offered"] is True