# -*- coding: utf-8 -*-
"""AS-E9 收尾清理：复用批末 settled 帧补拍 + 复用 settle 差分。

病根（真机剖面）：3 步 key 快批 717.4ms 中 `_emit_action_refreshed_screenshot`
192.8ms（未变基线 530.2ms）会再抓一次 JPEG 并等首探；`checkStepEffect` 49.9ms
几乎全是重新差分一次 settle 已算过的同两帧。

契约：
- `_emit_action_refreshed_screenshot(..., preCapturedPayload=...)` 有预捕获帧时
  直接在内存降档 JPEG（quality=60/max_edge=1600）并推送 refreshed 事件，不调用
  `waitForActionRefresh`/`manager.screenshot`；预捕获帧非法/缺失回退既有自适应等待；
- `runFastPlan(..., refreshOut={})` 在批末把 settled 帧（vision 模式复用 `_offerFreshFrame`
  已 settle 的帧；非 vision 模式用 lastStepAfterPayload 做一次 waitForFrameStable）
  放入 `refreshOut["payload"]`；`computer_fast` 把它交给补拍入口；
- `waitForStepSettle(..., diffOut={})` 暴露对 before 的差分结果；`checkStepEffect(...,
  precomputedDiff=...)` 在无 targetRegion 时复用该结果，不再重复差分。
"""
from __future__ import annotations

import base64
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import effect_check as ec
from neurova.computer_use import evidence_frames as ef
from neurova.computer_use import frame_cache as fc
from neurova.computer_use import frame_registry
from neurova.computer_use import mode_resolver
from neurova.computer_use import step_executor as se
from neurova.computer_use.fast_batch import FastPlan, FastStep
from neurova.tool_executor import ToolExecutor


def _image(size=(320, 180), color=(255, 255, 255), box=None, boxColor=(0, 0, 0)) -> Image.Image:
    img = Image.new("RGB", size, color)
    if box is not None:
        left, top, width, height = box
        for x in range(left, min(left + width, size[0])):
            for y in range(top, min(top + height, size[1])):
                img.putpixel((x, y), boxColor)
    return img


def _pngBytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestRefreshEmitterReuse:
    @pytest.mark.asyncio
    async def testPreCapturedPayloadSkipsWaitAndScreenshot(self, monkeypatch):
        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = SimpleNamespace(current_session_id="sess-e9-refresh")
        emits = []

        async def fakeEmit(self, tool, params, result, screenshot_base64=None, **kw):
            emits.append({"tool": tool, "result": dict(result), "shot": screenshot_base64})

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)

        async def forbiddenWait(*args, **kwargs):
            raise AssertionError("有 preCapturedPayload 时不得再走 waitForActionRefresh")

        monkeypatch.setattr("neurova.computer_use.action_refresh.waitForActionRefresh", forbiddenWait)

        class _Mgr:
            def __init__(self):
                self.calls = 0

            def screenshot(self, *args, **kwargs):
                self.calls += 1
                raise AssertionError("有 preCapturedPayload 时不得再 manager.screenshot")

        mgr = _Mgr()
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: mgr)
        payload = _image((3200, 1800), (10, 200, 30))
        await inst._emit_action_refreshed_screenshot(
            "computer_fast", {}, {"success": True}, preCapturedPayload=payload,
        )
        assert len(emits) == 1
        assert emits[0]["result"].get("refreshed") is True
        raw = base64.b64decode(emits[0]["shot"])
        img = Image.open(io.BytesIO(raw))
        assert img.format == "JPEG"
        assert img.size == (1600, 900), "面板预览仍按 max_edge=1600 降档"
        assert mgr.calls == 0

    @pytest.mark.asyncio
    async def testInvalidPreCapturedPayloadFallsBackToAdaptiveWait(self, monkeypatch):
        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = SimpleNamespace(current_session_id="sess-e9-fallback")
        emits = []

        async def fakeEmit(self, tool, params, result, screenshot_base64=None, **kw):
            emits.append(screenshot_base64)

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        waitCalls = []

        async def fakeWait(baseline, capture, **kwargs):
            waitCalls.append(True)
            return b"fallback-jpeg-bytes"

        monkeypatch.setattr("neurova.computer_use.action_refresh.waitForActionRefresh", fakeWait)

        class _Mgr:
            def screenshot(self, *args, **kwargs):
                return b"fallback-jpeg-bytes"

        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: _Mgr())
        await inst._emit_action_refreshed_screenshot(
            "computer_fast", {}, {"success": True}, preCapturedPayload=b"not-a-frame",
        )
        assert waitCalls == [True]
        assert len(emits) == 1 and emits[0] == base64.b64encode(b"fallback-jpeg-bytes").decode()


class TestRunFastPlanRefreshPayload:
    def _setup(self, monkeypatch, decisionProfile, images):
        monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "on")
        monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "on")
        monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "off")
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
        monkeypatch.setattr("neurova.computer_use.user_activity.lastInputAgeSeconds", lambda **kw: 999.0)
        monkeypatch.setattr("neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Idle")
        monkeypatch.setattr(fc, "settleSeconds", lambda: 0.0)
        frame_registry.resetForTest()
        fc.resetForTest()

        class _Auth:
            requires_sandbox = False
            auth_id = "auth-e9"

        step = FastStep(
            index=0, role="anchor", action="key", tool="computer_key",
            params={"key": "enter"}, action_class="typing", requires_frame=False,
        )
        plan = FastPlan(frame_id="f-1", anchor=step, followups=(), digest="e" * 12,
                        max_followups=7)
        monkeypatch.setattr(da, "consumeAuthorization", lambda digest, **kw: _Auth())
        monkeypatch.setattr(da, "isIssuedAuthorization", lambda authId: True)
        monkeypatch.setattr(da, "authorizationDigest", lambda authId: plan.digest)

        seq = list(images)

        class _Mgr:
            def __init__(self):
                self.rawCalls = 0
                self.screenshotCalls = 0

            def captureScreenImage(self):
                self.rawCalls += 1
                return seq[min(self.rawCalls - 1, len(seq) - 1)]

            def screenshot(self, *args, **kwargs):
                self.screenshotCalls += 1
                raise AssertionError("快批帧路径不得调用 screenshot")

            def screen_metadata(self):
                return {"pixel_size": [320, 180], "scale": 1.0}

        mgr = _Mgr()
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: mgr)

        class _Executor:
            def __init__(self):
                self._builtin_dispatch = {"computer_key": "_execute_computer_key"}

            async def _execute_computer_key(self, params):
                return {
                    "success": True,
                    "action_result": ar.build(
                        "global_input", "unverifiable", delivery="foreground", retry="reobserve",
                    ),
                }

        decision = mode_resolver.ComputerUseModeDecision(
            mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
            profile=decisionProfile,
            fast_actions=("key",), max_followups=7, allow_coords=True,
        )
        return _Executor(), plan, decision, mgr

    @pytest.mark.asyncio
    async def testVisionModeFillsRefreshOutWithSettledFreshPayload(self, monkeypatch):
        before = _image()
        after = _image(box=(20, 20, 60, 40))
        fresh = _image(box=(30, 20, 60, 40))
        ex, plan, decision, mgr = self._setup(
            monkeypatch, {"model": "m-vision", "vision": True}, [before, after, fresh]
        )
        from neurova.core import turn_context as tc
        tc.resetTurnPerceptionImage()
        refreshOut = {}
        out = await se.runFastPlan(
            ex, plan, decision=decision, tenantId="t1", sessionKey="s1", refreshOut=refreshOut,
        )
        assert out["fresh_frame_offered"] is True
        assert refreshOut.get("payload") is not None
        assert mgr.rawCalls == 3, "前帧 + settle 后帧 + fresh 稳定帧各一次（无额外补拍抓帧）"

    @pytest.mark.asyncio
    async def testNonVisionModeStillSettlesReusablePayload(self, monkeypatch):
        before = _image()
        after = _image(box=(20, 20, 60, 40))
        fresh = _image(box=(30, 20, 60, 40))
        ex, plan, decision, mgr = self._setup(
            monkeypatch, {"model": "m-text", "vision": False}, [before, after, fresh]
        )
        refreshOut = {}
        out = await se.runFastPlan(
            ex, plan, decision=decision, tenantId="t1", sessionKey="s1", refreshOut=refreshOut,
        )
        assert out["fresh_frame_offered"] is False
        assert out["fresh_frame_omitted"] == "vision_unavailable"
        assert refreshOut.get("payload") is not None
        assert mgr.rawCalls == 3, "非 vision 也只用一次 waitForFrameStable 抓面板帧"

    @pytest.mark.asyncio
    async def testComputerFastPassesRefreshPayloadToEmitter(self, monkeypatch):
        from neurova.tool_layers import computer_fast_tools as cft

        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = SimpleNamespace(current_session_id="sess-e9-fast")
        decision = mode_resolver.ComputerUseModeDecision(
            mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
            profile={"model": "m-text", "vision": False},
            fast_actions=("key",), max_followups=7, allow_coords=True,
        )
        monkeypatch.setattr(mode_resolver, "resolveComputerUseMode", lambda **kw: decision)
        monkeypatch.setattr("neurova.computer_use.mode_exposure.fastExecutionRefusal", lambda **kw: None)
        payload = _image((200, 100), (0, 255, 0))
        seen = {}

        async def fakeRunFast(executor, plan, *, decision, tenantId="", sessionKey="", refreshOut=None):
            seen["refreshOut"] = refreshOut
            if refreshOut is not None:
                refreshOut["payload"] = payload
            return {"success": True, "executed_steps": 1}

        monkeypatch.setattr(se, "runFastPlan", fakeRunFast)

        async def fakeEmit(self, *args, **kwargs):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        refreshCalls = []

        async def fakeRefresh(self, tool, params, result, **kwargs):
            refreshCalls.append((tool, kwargs))

        monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fakeRefresh)
        monkeypatch.setattr(inst, "_somSessionKey", lambda: "sess-e9-fast")
        out = await inst._execute_computer_fast({"anchor": {"action": "key", "key": "enter"}})
        assert out["success"] is True
        assert seen.get("refreshOut") is not None
        assert refreshCalls and refreshCalls[0][0] == "computer_fast"
        assert refreshCalls[0][1].get("preCapturedPayload") is payload


class TestDiffReuse:
    def testWaitForStepSettlePopulatesDiffOut(self):
        clock = [0.0]

        def sleepFn(seconds):
            clock[0] += float(seconds)

        diffOut = {}
        result = fc.waitForStepSettle(
            b"before",
            lambda: b"after",
            maxWaitSeconds=0.3,
            pollSeconds=0.05,
            sleepFn=sleepFn,
            nowFn=lambda: clock[0],
            differFn=lambda before, after: True,
            diffOut=diffOut,
        )
        assert result == b"after"
        assert diffOut.get("diff") is True

    def testCheckStepEffectUsesPrecomputedDiffWithoutReframingDiff(self, monkeypatch):
        def forbidden(*args, **kwargs):
            raise AssertionError("已提供 precomputedDiff 时不得重复 _diffFrames")

        monkeypatch.setattr(ec, "_diffFrames", forbidden)
        step = SimpleNamespace(action="key", tool="computer_key", params={"key": "enter"})
        base = ar.build("global_input", "unverifiable", delivery="foreground", retry="reobserve")
        outTrue = ec.checkStepEffect(
            step, b"a", b"b", base, None, precomputedDiff=True,
        )
        assert outTrue["effect"] == "partial" and outTrue["evidence"] == ["screenshot_diff"]
        outFalse = ec.checkStepEffect(
            step, b"a", b"b", base, None, precomputedDiff=False,
        )
        assert outFalse["effect"] == "suspected_noop"

    @pytest.mark.asyncio
    async def testStepExecutorReusesSettleDiffForRegionlessSteps(self, monkeypatch):
        before = _image()
        after = _image(box=(20, 20, 60, 40))
        ex, plan, decision, mgr = TestRunFastPlanRefreshPayload._setup(
            None, monkeypatch, {"model": "m-text", "vision": False}, [before, after, after]
        )
        monkeypatch.setattr(fc, "settleSeconds", lambda: 0.05)

        def forbidden(*args, **kwargs):
            raise AssertionError("无 targetRegion 步应复用 settle 差分，不得重复 _diffFrames")

        monkeypatch.setattr(ec, "_diffFrames", forbidden)
        out = await se.runFastPlan(
            ex, plan, decision=decision, tenantId="t1", sessionKey="s1",
        )
        anchor = out["anchor"]
        assert anchor["action_result"]["effect"] == "partial"
        assert anchor["action_result"]["evidence"] == ["screenshot_diff"]

    @pytest.mark.asyncio
    async def testCoordStepStillComputesRegionDiff(self, monkeypatch):
        # click 有 targetRegion：全帧 settle diff 不能替代区域差分
        before = _image((320, 180))
        after = _image((320, 180), box=(305, 140, 10, 20))  # 变化在目标区域 (0..300) 之外
        ex, plan, decision, mgr = TestRunFastPlanRefreshPayload._setup(
            None, monkeypatch, {"model": "m-text", "vision": False}, [before, after, after]
        )
        monkeypatch.setattr(fc, "settleSeconds", lambda: 0.05)
        # 将 plan 替换为 click 坐标步；_Executor 补 computer_click 分派
        clickStep = FastStep(
            index=0, role="anchor", action="click", tool="computer_click",
            params={"x": 10, "y": 10}, action_class="pointer", requires_frame=False,
        )
        clickPlan = FastPlan(frame_id="f-1", anchor=clickStep, followups=(), digest="c" * 12,
                             max_followups=7)
        monkeypatch.setattr(da, "consumeAuthorization", lambda digest, **kw: SimpleNamespace(
            requires_sandbox=False, auth_id="auth-click"))
        monkeypatch.setattr(da, "authorizationDigest", lambda authId: clickPlan.digest)

        async def click(self, params):
            return {"success": True, "action_result": ar.build(
                "global_input", "unverifiable", delivery="foreground", retry="reobserve")}

        ex._builtin_dispatch["computer_click"] = "_execute_computer_click"
        ex._execute_computer_click = click.__get__(ex, type(ex))
        out = await se.runFastPlan(
            ex, clickPlan, decision=decision, tenantId="t1", sessionKey="s1",
        )
        anchor = out["anchor"]
        # 目标区域 (0,0,300,300) 内无变化 → 必须仍走区域差分得 suspected_noop，
        # 不得把全帧 settle diff=True 直接复用来判 partial。
        assert anchor["action_result"]["effect"] == "suspected_noop"