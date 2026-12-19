# -*- coding: utf-8 -*-
"""A4 · TurnVisionBudget 单一预算对象：唯一公共写入口、二次请求拒绝、上下文自适应上限、
payload 私有、快批批末单次申请与省略原因。
"""
from __future__ import annotations

import ast
import asyncio
import base64
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from neurova.core import turn_context as tc


def _png(color=(12, 34, 56)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, format="PNG")
    return buf.getvalue()


FAKE_PNG = base64.b64encode(_png()).decode("ascii")
FAKE_PNG2 = base64.b64encode(_png((99, 88, 77))).decode("ascii")


def _available():
    from neurova.computer_use import capability_state

    return capability_state.CapabilityReading(
        "vision", capability_state.CAP_AVAILABLE, capability_state.OWNER_AGENT, "test"
    )


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(tc, "_resolveVisionBudgetLimit", lambda: 1)
    tc.resetTurnPerceptionImage()
    yield
    tc.resetTurnPerceptionImage()


class TestBudgetSingleWriteEntry:
    def test_sourcesAreClosedEnum(self):
        assert tc.VISION_SOURCES == frozenset({"gap", "fast_batch", "stream"})
        with pytest.raises(ValueError):
            tc.requestTurnVision(FAKE_PNG, "bogus")
        for source in ("gap", "fast_batch", "stream"):
            tc.resetTurnPerceptionImage()
            assert tc.requestTurnVision(FAKE_PNG, source) is True

    def test_secondRequestWhilePendingIsRefusedAndDoesNotOverwrite(self):
        assert tc.requestTurnVision(FAKE_PNG, "gap", toolName="computer_screenshot") is True
        assert tc.requestTurnVision(FAKE_PNG2, "fast_batch", toolName="computer_fast") is False
        pending = tc.peekTurnPerceptionImage()
        assert pending["base64"] == FAKE_PNG
        assert pending["source"] == "gap"

    def test_consumptionAllowsNextRequestOnlyWithinBudget(self, monkeypatch):
        monkeypatch.setattr(tc, "_resolveVisionBudgetLimit", lambda: 2)
        tc.resetTurnPerceptionImage()
        assert tc.requestTurnVision(FAKE_PNG, "gap") is True
        take = tc.takeTurnPerceptionImage()
        assert take is not None and take["base64"] == FAKE_PNG
        assert tc.requestTurnVision(FAKE_PNG2, "fast_batch") is True
        assert tc.takeTurnPerceptionImage() is not None
        assert tc.requestTurnVision(FAKE_PNG, "stream") is False  # 超出上限 2

    def test_payloadIsPrivate(self):
        budget = tc.TurnVisionBudget()
        assert "payload" not in tc.TurnVisionBudget.__slots__
        assert type(budget).payload.fset is None
        with pytest.raises(AttributeError):
            budget.payload = {"base64": FAKE_PNG}  # type: ignore[misc]

    def test_noPublicWritablePayloadAssignmentInProduction(self):
        """AST 守卫：生产代码不得直接给感知槽 payload 赋值（唯一写入口 requestTurnVision）。"""
        from pathlib import Path

        root = Path(__file__).resolve().parents[3] / "neurova"
        offenders = []
        for path in root.rglob("*.py"):
            if path.name == "turn_context.py":
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (isinstance(target, ast.Attribute) and target.attr == "payload"
                                and isinstance(target.value, ast.Name)
                                and "slot" in target.value.id.lower()):
                            offenders.append(f"{path.name}:{node.lineno}")
        assert offenders == [], f"外部代码直接写入感知槽 payload: {offenders}"


class TestBudgetLimitAdaptive:
    def test_contextWindowScalesBudgetAndHardCap(self):
        from neurova.computer_use.mode_resolver import (
            MAX_PERCEPTION_IMAGES_HARD_CAP,
            perceptionImageBudgetForContext,
        )

        assert MAX_PERCEPTION_IMAGES_HARD_CAP == 3
        assert perceptionImageBudgetForContext(None) == 1
        assert perceptionImageBudgetForContext(128_000) == 1
        assert perceptionImageBudgetForContext(200_000) == 2
        assert perceptionImageBudgetForContext(1_000_000) == 3

    def test_budgetUsesContextAdaptiveLimit(self, monkeypatch):
        monkeypatch.setattr(tc, "_resolveVisionBudgetLimit", lambda: 2)
        tc.resetTurnPerceptionImage()
        assert tc.turnVisionBudgetLimit() == 2
        assert tc.requestTurnVision(FAKE_PNG, "fast_batch") is True
        tc.takeTurnPerceptionImage()
        assert tc.requestTurnVision(FAKE_PNG2, "fast_batch") is True
        tc.takeTurnPerceptionImage()
        assert tc.requestTurnVision(FAKE_PNG, "fast_batch") is False


class TestGapSemanticsPreserved:
    def test_gapSourceStillNeedsNamedGapBeforeClaim(self, monkeypatch):
        from neurova.agent.loops import perception_gate
        from neurova.computer_use import capability_state

        monkeypatch.setattr(capability_state, "reading", lambda name, **kw: _available())
        tc.offerTurnPerceptionImage(FAKE_PNG, "computer_screenshot")
        assert perception_gate.claimTurnPerception() is None, "无感知缺口不应给图"
        tc.markTurnPerceptionGap("browser_dom_snapshot")
        offer = perception_gate.claimTurnPerception()
        assert offer is not None and offer["bytes"]

    def test_fastBatchSourceClaimableWithoutGapButStillVisionGate(self, monkeypatch):
        from neurova.agent.loops import perception_gate
        from neurova.computer_use import capability_state

        monkeypatch.setattr(capability_state, "reading", lambda name, **kw: _available())
        assert tc.requestTurnVision(FAKE_PNG, "fast_batch", toolName="computer_fast") is True
        offer = perception_gate.claimTurnPerception()
        assert offer is not None
        assert offer.get("source") == "fast_batch"

        tc.resetTurnPerceptionImage()
        monkeypatch.setattr(
            capability_state, "reading",
            lambda name, **kw: capability_state.CapabilityReading(
                "vision", capability_state.CAP_NOT_CONFIGURED, capability_state.OWNER_HOST, "no"),
        )
        assert tc.requestTurnVision(FAKE_PNG, "fast_batch", toolName="computer_fast") is True
        assert perception_gate.claimTurnPerception() is None


class TestFastBatchFreshFrameOffer:
    def _setupExecutor(self, monkeypatch, decisionProfile=None):
        from neurova.computer_use import mode_resolver as mr
        from neurova.computer_use import desktop_pause, foreground_lease
        from neurova.computer_use import desktop_authorizer as da
        from neurova.computer_use import frame_cache as fc
        from neurova.tool_executor import ToolExecutor

        # 本组用例只钉 A4 感知图预算/批末单次申请；A5 逐步效果核验由 test_effect_check 覆盖
        monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "off")

        decision = mr.ComputerUseModeDecision(
            mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
            profile=decisionProfile if decisionProfile is not None else {"model": "m-vision", "vision": True},
            fast_actions=("type", "key"), max_followups=7, allow_coords=True,
        )
        monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: decision)
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
        monkeypatch.setattr("neurova.computer_use.runtime_policy.get_runtime_mode", lambda: "full")
        monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
        monkeypatch.setattr("neurova.computer_use.session_pool.get_default_desktop_pool", lambda: None)
        tc._session_id_var.set("s1")
        tc.resetTurnPerceptionImage()
        foreground_lease.resetForTest()
        desktop_pause.resetForTest()
        da.resetIssuedForTest()
        mr.resetCircuitForTest()
        fc.resetForTest()
        from neurova.computer_use import user_activity

        monkeypatch.setattr(user_activity, "lastInputAgeSeconds", lambda **kw: 999.0)
        monkeypatch.setattr(user_activity, "foregroundWindowTitle", lambda: "Idle")

        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = SimpleNamespace(
            config=SimpleNamespace(agent_id="a1"), _current_user_id="u1",
            current_session_id=None,
        )

        async def fakeEmit(self, *a, **k):
            return None

        async def fakeRefresh(self, *a, **k):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fakeRefresh)
        monkeypatch.setattr(ToolExecutor, "_record_desktop_audit", lambda self, *a, **k: None)
        return inst, fc

    def _patchManager(self, monkeypatch, frames):
        from neurova.computer_use import get_computer_use_manager as real_get

        calls = {"n": 0}

        class FakeMgr:
            def screenshot(self, region=None, **kw):
                idx = min(calls["n"], len(frames) - 1)
                calls["n"] += 1
                return frames[idx]

            def screen_metadata(self):
                return {"pixel_size": [8, 8], "scale": 1.0}

        orig = real_get

        def _get():
            return FakeMgr()

        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", _get)
        return calls

    @pytest.mark.asyncio
    async def test_freshFrameOfferedOnceAtBatchEndAndStoredInCache(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "on")
        inst, fc = self._setupExecutor(monkeypatch)
        from neurova.tool_executor import ToolExecutor

        async def fakeType(self, params):
            return {"success": True, "action_result": {
                "route": "uia", "effect": "confirmed", "delivery": "background",
                "evidence": ["value_readback"], "action_sent": True}}

        async def fakeKey(self, params):
            return {"success": True, "action_result": {
                "route": "global_input", "effect": "unverifiable", "delivery": "foreground",
                "action_sent": True}}

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fakeType)
        monkeypatch.setattr(ToolExecutor, "_execute_computer_key", fakeKey)
        png = _png()
        self._patchManager(monkeypatch, [png])
        requests = []
        origReq = tc.requestTurnVision

        def counting(b64, source, **kw):
            requests.append(source)
            return origReq(b64, source, **kw)

        monkeypatch.setattr(tc, "requestTurnVision", counting)
        out = await inst._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "type", "text": "hi"}, "followups": [{"action": "key", "key": "enter"}]},
        )
        assert out["fresh_frame_offered"] is True
        assert out["fresh_frame_omitted"] == ""
        assert requests == ["fast_batch"], "批末只申请一次（绝不按步）"
        pending = tc.peekTurnPerceptionImage()
        assert pending is not None
        assert pending["source"] == "fast_batch"
        assert pending["frameId"] == out["fresh_frame_id"]
        stored = fc.getFrame(SessionScope("t1", "s1"), out["fresh_frame_id"])
        assert stored is not None and stored.pngBytes == png

    @pytest.mark.asyncio
    async def test_budgetAlreadyUsedReportsTurnBudgetUsedWithoutOverwrite(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "on")
        inst, _fc = self._setupExecutor(monkeypatch)
        from neurova.tool_executor import ToolExecutor

        async def fakeType(self, params):
            return {"success": True, "action_result": {
                "route": "uia", "effect": "confirmed", "delivery": "background",
                "evidence": ["value_readback"], "action_sent": True}}

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fakeType)
        self._patchManager(monkeypatch, [_png(), _png((1, 2, 3))])
        assert tc.requestTurnVision(FAKE_PNG, "gap", toolName="computer_screenshot") is True
        out = await inst._execute_builtin_tool(
            "computer_fast", {"anchor": {"action": "type", "text": "hi"}, "followups": []}
        )
        assert out["fresh_frame_offered"] is False
        assert out["fresh_frame_omitted"] == "turn_budget_used"
        pending = tc.peekTurnPerceptionImage()
        assert pending["base64"] == FAKE_PNG, "原待取图不得被覆盖"

    @pytest.mark.asyncio
    async def test_framesEnvOffAndVisionMissingOmitReasons(self, monkeypatch):
        inst, _fc = self._setupExecutor(monkeypatch)
        from neurova.tool_executor import ToolExecutor

        async def fakeType(self, params):
            return {"success": True, "action_result": {
                "route": "uia", "effect": "confirmed", "delivery": "background",
                "evidence": ["value_readback"], "action_sent": True}}

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fakeType)
        monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "off")
        out = await inst._execute_builtin_tool(
            "computer_fast", {"anchor": {"action": "type", "text": "hi"}, "followups": []}
        )
        assert out["fresh_frame_offered"] is False
        assert out["fresh_frame_omitted"] == "frames_disabled"
        assert tc.peekTurnPerceptionImage() is None

        inst2, _fc2 = self._setupExecutor(monkeypatch, decisionProfile={"model": "m-text", "vision": False})
        monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "on")
        async def fakeType2(self, params):
            return {"success": True, "action_result": {
                "route": "uia", "effect": "confirmed", "delivery": "background",
                "evidence": ["value_readback"], "action_sent": True}}
        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fakeType2)
        out2 = await inst2._execute_builtin_tool(
            "computer_fast", {"anchor": {"action": "type", "text": "hi"}, "followups": []}
        )
        assert out2["fresh_frame_offered"] is False
        assert out2["fresh_frame_omitted"] == "vision_unavailable"
        assert tc.peekTurnPerceptionImage() is None


from neurova.computer_use.scoped_state import SessionScope  # noqa: E402
