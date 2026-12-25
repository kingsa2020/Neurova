# -*- coding: utf-8 -*-
"""A3 · 快模执行核心（单锚点批 + 共享授权器 + 逐步停步 + 不重试）。

通过真实 `ToolExecutor._execute_builtin_tool("computer_fast", ...)` 走完整：
模式门 → 参数归一 → DesktopAuthorizer.gateFastPlan → 授权槽 → SharedStepExecutor
→ 既有 `_execute_computer_*` 执行体（替身只替换最末端动作实现）。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import desktop_pause
from neurova.computer_use import foreground_lease
from neurova.computer_use import mode_exposure
from neurova.computer_use import mode_resolver as mr
from neurova.computer_use import step_executor as se
from neurova.core import turn_context as tc
from neurova.tool_executor import ToolExecutor


def _fastDecision(**overrides):
    base = dict(
        mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
        profile={"model": "m1"}, fast_actions=("type", "key", "click", "wait"),
        max_followups=7, allow_coords=True,
    )
    base.update(overrides)
    return mr.ComputerUseModeDecision(**base)


def _executor():
    inst = ToolExecutor.__new__(ToolExecutor)
    inst._agent = SimpleNamespace(
        config=SimpleNamespace(agent_id="a1"), _current_user_id="u1",
        current_session_id=None,
    )
    return inst


def _ok(effect="unverifiable", route="global_input", delivery="foreground", evidence=None):
    result = {"success": True}
    if evidence:
        result["action_result"] = ar.build(route, effect, delivery=delivery, evidence=evidence)
    elif effect == "refused":
        result = {"success": False, "error": "refused", "action_result": ar.refused(route, "backend_error")}
    else:
        result["action_result"] = ar.build(route, effect, delivery=delivery,
                                           evidence=None, retry="reobserve" if effect == "unverifiable" else None)
    return result


@pytest.fixture()
def fastEnv(monkeypatch):
    """把模式/授权/审计/事件/时间等外围替换为可控替身；执行体末端动作由各用例定义。

    A3/A4 用例断言的是 effect_check 之前的收据形状（unverifiable 等）；A5 效果核验
    由 test_effect_check.py 在默认开启下覆盖，这里按回滚开关固定旧档。
    """
    monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "off")
    monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: _fastDecision())
    monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
    monkeypatch.setattr("neurova.computer_use.runtime_policy.get_runtime_mode", lambda: "full")
    monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
    monkeypatch.setattr("neurova.computer_use.session_pool.get_default_desktop_pool", lambda: None)
    tc._session_id_var.set("s1")
    foreground_lease.resetForTest()
    desktop_pause.resetForTest()
    da.resetIssuedForTest()
    mr.resetCircuitForTest()

    async def fakeEmit(self, *a, **k):
        return None

    async def fakeRefresh(self, *a, **k):
        return None

    monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
    monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fakeRefresh)
    monkeypatch.setattr(ToolExecutor, "_record_desktop_audit", lambda self, *a, **k: None)
    from neurova.computer_use import user_activity

    monkeypatch.setattr(user_activity, "lastInputAgeSeconds", lambda **kw: 999.0)
    monkeypatch.setattr(user_activity, "foregroundWindowTitle", lambda: "Idle")
    yield
    foreground_lease.resetForTest()
    desktop_pause.resetForTest()
    da.resetIssuedForTest()


class TestExecutionBasics:
    @pytest.mark.asyncio
    async def test_typingChainRunsInOrderAndReturnsEnvelope(self, monkeypatch, fastEnv):
        calls = []

        async def fake_type(self, params):
            calls.append(("type", dict(params)))
            return _ok()

        async def fake_key(self, params):
            calls.append(("key", dict(params)))
            return _ok()

        async def fake_wait(self, params):
            calls.append(("wait", dict(params)))
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        monkeypatch.setattr(ToolExecutor, "_execute_computer_key", fake_key)
        monkeypatch.setattr(ToolExecutor, "_execute_computer_wait", fake_wait)
        params = {
            "anchor": {"action": "type", "text": "Hello"},
            "followups": [{"action": "key", "key": "enter"}, {"action": "wait", "condition": "stable"}],
        }
        out = await _executor()._execute_builtin_tool("computer_fast", params)
        assert [c[0] for c in calls] == ["type", "key", "wait"]
        assert calls[0][1]["text"] == "Hello"
        assert calls[1][1]["key"] == "enter"
        assert out["success"] is True
        assert out["mode"] == "fast"
        assert out["mode_reason"]
        assert out["anchor"]["action"] == "type"
        assert [f["action"] for f in out["followups"]] == ["key", "wait"]
        assert out["batch_effect"] == "unverifiable"
        assert out["completion"] == "unverifiable"
        assert out["needs_observation"] is True
        assert out["stopped_at"] is None
        for step in [out["anchor"], *out["followups"]]:
            arv = step["action_result"]
            assert arv["effect"] in ar.EFFECTS

    @pytest.mark.asyncio
    async def test_withoutAuthorizationSlotZeroActions(self, monkeypatch, fastEnv):
        ran = []

        async def fake_type(self, params):
            ran.append(1)
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        out = await _executor()._execute_builtin_tool(
            "computer_fast", {"anchor": {"action": "type", "text": "x"}, "followups": []}
        )
        assert out["success"] is True and ran == [1]
        # 直接调 step_executor 无 receipt → 内部拒绝（零调用）
        step = se.FastStep(index=0, role="anchor", action="type", tool="computer_type",
                           params={"text": "x"}, action_class="typing", requires_frame=False)
        with pytest.raises(se.StepRefusal):
            await se.runStep(_executor(), step, None)
        assert ran == [1]

    @pytest.mark.asyncio
    async def test_malformedShapeZeroActions(self, monkeypatch, fastEnv):
        ran = []
        monkeypatch.setattr(da, "authorizePlan", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应进入授权")))
        out = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "click", "x": 1, "y": 2}, "frame_id": "f-1",
             "followups": [{"action": "type", "text": "x"}]},
        )
        assert out["success"] is False
        assert out["action_result"]["effect"] == "refused"
        assert out["action_result"]["refusal_code"] == "unsupported_method"
        assert ran == []

    @pytest.mark.asyncio
    async def test_missingOrStaleFrameZeroActions(self, monkeypatch, fastEnv):
        ran = []

        async def fake_click(self, params):
            ran.append(1)
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_click", fake_click)
        out = await _executor()._execute_builtin_tool(
            "computer_fast", {"anchor": {"action": "click", "x": 1, "y": 2}, "followups": []}
        )
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "stale_frame"
        assert ran == []
        monkeypatch.setattr(
            "neurova.computer_use.frame_registry.checkFresh",
            lambda sessionKey, frameId: (False, "stale_frame"),
        )
        out2 = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "click", "x": 1, "y": 2}, "frame_id": "f-old", "followups": []},
        )
        assert out2["action_result"]["refusal_code"] == "stale_frame"
        assert ran == []


class TestStopRules:
    @pytest.mark.asyncio
    async def test_pointerSuspectedNoopStopsWithoutFollowups(self, monkeypatch, fastEnv):
        monkeypatch.setattr(
            "neurova.computer_use.frame_registry.checkFresh",
            lambda sessionKey, frameId: (True, ""),
        )
        calls = []

        async def fake_click(self, params):
            calls.append("click")
            return _ok("suspected_noop")

        async def fake_wait(self, params):
            calls.append("wait")
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_click", fake_click)
        monkeypatch.setattr(ToolExecutor, "_execute_computer_wait", fake_wait)
        out = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "click", "x": 1, "y": 2}, "frame_id": "f-1",
             "followups": [{"action": "wait", "condition": "changed"}]},
        )
        assert calls == ["click"], "suspected_noop 后不得执行 followup"
        assert out["success"] is False
        assert out["stopped_at"] == 0
        assert out["stop_reason"] == "suspected_noop"
        assert out["followups"] == []

    @pytest.mark.asyncio
    async def test_stepExceptionNotRetriedAndStops(self, monkeypatch, fastEnv):
        calls = []

        async def fake_type(self, params):
            calls.append("type")
            raise RuntimeError("boom")

        async def fake_key(self, params):
            calls.append("key")
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        monkeypatch.setattr(ToolExecutor, "_execute_computer_key", fake_key)
        out = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "type", "text": "x"},
             "followups": [{"action": "key", "key": "enter"}]},
        )
        assert calls.count("type") == 1, "步骤异常不得重试"
        assert "key" not in calls
        assert out["success"] is False
        assert out["stop_reason"] == "step_exception"
        assert out["anchor"]["action_result"]["effect"] in ("refused", "unverifiable", "outcome_unknown")

    @pytest.mark.asyncio
    async def test_cancelAndPauseStopRemainingSteps(self, monkeypatch, fastEnv):
        from neurova.core import cancel_token as ct

        state = {"cancelled": False}

        class FakeToken:
            def cancelled(self):
                return state["cancelled"]

        monkeypatch.setattr(ct, "getTurnCancelToken", lambda: FakeToken())
        calls = []

        async def fake_type(self, params):
            calls.append("type")
            return _ok()

        async def fake_key(self, params):
            calls.append("key")
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        monkeypatch.setattr(ToolExecutor, "_execute_computer_key", fake_key)
        # 取消：anchor 执行后置位
        async def fakeTypeCancel(self, params):
            calls.append("type")
            state["cancelled"] = True
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fakeTypeCancel)
        out = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "type", "text": "x"},
             "followups": [{"action": "key", "key": "enter"}]},
        )
        assert calls == ["type"]
        assert out["success"] is False
        assert out["stop_reason"] == "cancelled"

        # 暂停位：anchor 执行后置暂停位
        state["cancelled"] = False
        calls.clear()
        monkeypatch.setattr(ct, "getTurnCancelToken", lambda: None)

        async def fakeTypePause(self, params):
            calls.append("type")
            desktop_pause.pauseSession("t1", "s1", "user")
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fakeTypePause)
        out2 = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "type", "text": "x"},
             "followups": [{"action": "key", "key": "enter"}]},
        )
        assert calls == ["type"]
        assert out2["stop_reason"] == "paused"

    @pytest.mark.asyncio
    async def test_targetWindowPresenceStopsButBackgroundDoesNot(self, monkeypatch, fastEnv):
        from neurova.computer_use import delivery_policy
        from neurova.computer_use import user_activity

        # §3.3-6：两处在场开关统一默认 off；本用例验证启用后的行为
        monkeypatch.setenv(delivery_policy.PRESENCE_ENV, "1")
        state = {"age": 99.0, "fg": "Notepad"}
        monkeypatch.setattr(user_activity, "lastInputAgeSeconds", lambda **kw: state["age"])
        monkeypatch.setattr(user_activity, "foregroundWindowTitle", lambda: state["fg"])
        calls = []

        async def fake_type(self, params):
            calls.append("type")
            state["age"] = 0.5
            return _ok()

        async def fake_key(self, params):
            calls.append("key")
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        monkeypatch.setattr(ToolExecutor, "_execute_computer_key", fake_key)
        # 目标窗口=批初前台 Notepad，anchor 后用户输入发生在目标窗口 → 停
        out = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "type", "text": "x"},
             "followups": [{"action": "key", "key": "enter"}]},
        )
        assert calls == ["type"]
        assert out["stop_reason"] == "user_control"

        # 后台应用（Chrome）活动不打断
        state.update({"age": 99.0, "fg": "Notepad"})
        calls.clear()

        async def fakeTypeAgain(self, params):
            calls.append("type")
            state["age"] = 0.5
            state["fg"] = "Chrome"
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fakeTypeAgain)
        out2 = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "type", "text": "x"},
             "followups": [{"action": "key", "key": "enter"}]},
        )
        assert calls == ["type", "key"]
        assert out2["success"] is True


class TestAuthorizationIntegration:
    @pytest.mark.asyncio
    async def test_noImplicitApprovalWhenApprovalSubsystemDown(self, monkeypatch, fastEnv):
        from neurova.computer_use import runtime_policy as rp

        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "review")

        def _boom(*a, **k):
            raise RuntimeError("approval down")

        monkeypatch.setattr("neurova.security.approval_manager.get_approval_manager", _boom)
        ran = []

        async def fake_type(self, params):
            ran.append(1)
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        out = await _executor()._execute_builtin_tool(
            "computer_fast", {"anchor": {"action": "type", "text": "x"}, "followups": []}
        )
        assert ran == []
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "permission_required"

    @pytest.mark.asyncio
    async def test_riskyWithoutIsolationAsksApprovalOnce(self, monkeypatch, fastEnv):
        created = []

        class FakeAM:
            def create_approval_request(self, **kw):
                created.append(kw)
                return SimpleNamespace(request_id="req-risky-1")

        monkeypatch.setattr("neurova.security.approval_manager.get_approval_manager", lambda *a, **k: FakeAM())
        ran = []

        async def fake_type(self, params):
            ran.append(1)
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        out = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "type", "text": "delete all files"}, "followups": []},
        )
        assert ran == []
        assert out["pending_approval"] is True
        assert out["approval_id"] == "req-risky-1"
        assert len(created) == 1
        assert created[0]["metadata"]["tool_name"] == "computer_fast"
        assert created[0]["metadata"]["plan_digest"]

    @pytest.mark.asyncio
    async def test_riskGateOffPermitsExecution(self, monkeypatch, fastEnv):
        monkeypatch.setenv("NEUROVA_CU_FAST_RISK_GATE", "off")
        ran = []

        async def fake_type(self, params):
            ran.append(1)
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        out = await _executor()._execute_builtin_tool(
            "computer_fast",
            {"anchor": {"action": "type", "text": "delete all files"}, "followups": []},
        )
        assert ran == [1]
        assert out["success"] is True

    @pytest.mark.asyncio
    async def test_authorizationCannotBeReplayedCrossTenant(self, monkeypatch, fastEnv):
        from neurova.computer_use import fast_batch as _fb

        params = {"anchor": {"action": "type", "text": "x"}, "followups": []}
        plan = _fb.validateFastPlan(params, sessionKey="s1", maxFollowups=7)
        auth, refusal = da.gateFastPlan(_executor(), "computer_fast", params)
        assert refusal is None and auth is not None
        # 跨租户消费：当前身份已改为 t2
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t2")
        tok = da.bindPlanAuthorization(auth)
        try:
            assert da.consumeAuthorization(plan.digest, tenant_id="t2", session_key="s1") is None
        finally:
            da.resetPlanAuthorization(tok)
        ran = []

        async def fake_type(self, params):
            ran.append(1)
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        out = await se.runFastPlan(_executor(), plan, decision=_fastDecision(),
                                   tenantId="t2", sessionKey="s1")
        assert ran == []
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "permission_required"

    @pytest.mark.asyncio
    async def test_executeDoesNotReenterToolExecutorExecute(self, monkeypatch, fastEnv):
        called = []

        async def fake_type(self, params):
            return _ok()

        monkeypatch.setattr(ToolExecutor, "_execute_computer_type", fake_type)
        orig_execute = ToolExecutor.execute

        async def boom(self, *a, **k):
            called.append(1)
            raise AssertionError("不得嵌套重入 ToolExecutor.execute")

        monkeypatch.setattr(ToolExecutor, "execute", boom)
        out = await _executor()._execute_builtin_tool(
            "computer_fast", {"anchor": {"action": "type", "text": "x"}, "followups": []}
        )
        assert called == []
        assert out["success"] is True
        assert ToolExecutor.execute is boom
        assert orig_execute is not boom
