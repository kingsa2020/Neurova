# -*- coding: utf-8 -*-
"""B2 · 轮级轻量护栏：TurnComputerState / fast_batch state / fast_decider。

验收：
- TurnComputerState 必带 SessionScope（缺 tenant/session 构造失败）；轮首换新不串轮；
  跨会话隔离；并发子任务共享同一对象引用；无持久化；
- computer_fast 结果顶层 `state`：remaining_fast_calls/remaining_steps/unverified_actions/
  stall/last_effect/repeated_failure；阈值（只看不做 3 次、重复失败 2 次）在 next_hint
  给确定性文案；`NEUROVA_CU_TASK_STATE=off` 不附 state；
- ledger/retry 门/journal/stall 读数同源（不新建账本/不二次截图）；
- fast_decider 自动选择快模型、超时/无模型 fail-soft 规则、预算封顶、失败不阻断、
  只补 next_hint 不覆盖 action_result 封闭契约；无新增第三方依赖。
"""
from __future__ import annotations

import asyncio
import contextvars
import threading
from types import SimpleNamespace

import pytest

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import fast_batch as fb
from neurova.computer_use import fast_decider as fd
from neurova.computer_use import mode_resolver as mr
from neurova.computer_use import step_executor as se
from neurova.computer_use import task_state as ts
from neurova.computer_use import verification_ledger
from neurova.computer_use.scoped_state import SessionScope
from neurova.computer_use.stall_guard import StallGuard
from neurova.core import turn_context as tc


@pytest.fixture(autouse=True)
def _fresh():
    tc.resetTurnComputerState()
    verification_ledger.resetForTest()
    yield
    tc.resetTurnComputerState()
    verification_ledger.resetForTest()


def _scope(tenant="t1", session="s1"):
    return SessionScope(tenant, session)


class _FakeExec:
    _builtin_dispatch = {"computer_type": "_execute_computer_type"}

    def __init__(self, result=None, tenant_lock=None):
        self._result = result or {
            "success": True,
            "action_result": ar.build(
                "uia", "confirmed", delivery="background", evidence=["value_readback"]
            ),
        }
        if tenant_lock is not None:
            self._retryLedger = {}
            self._retryLedgerLock = tenant_lock

    def _somSessionKey(self):
        return "s1"

    async def _execute_computer_type(self, params):
        return dict(self._result)


def _decision():
    return mr.ComputerUseModeDecision(
        mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
        profile={"model": "m", "vision": False}, fast_actions=("type",),
        max_followups=0, allow_coords=False,
    )


def _bind(plan):
    auth, refusal = da.authorizePlan(
        plan, da.AuthorizationContext(runtime_mode="full", tenant_id="t1", session_key="s1")
    )
    assert refusal is None and auth is not None
    return da.bindPlanAuthorization(auth)


class TestTurnComputerState:
    def test_requiresSessionScopeWithTenantAndSession(self):
        with pytest.raises(ValueError):
            _scope("", "s1")
        with pytest.raises(ValueError):
            _scope("t1", "")
        with pytest.raises(TypeError):
            tc.TurnComputerState(("t1", "s1"))
        with pytest.raises(TypeError):
            tc.TurnComputerState(SimpleNamespace())
        state = tc.TurnComputerState(_scope())
        assert state.scope == _scope()
        assert state.fastCalls == 0 and state.fastSteps == 0
        assert state.lastEffect == "" and state.consecutiveLookOnly == 0
        assert state.noticesEmitted == 0

    def test_newTurnReplacesObjectWithoutBleed(self):
        state1 = tc.currentTurnComputerState(_scope())
        state1.recordFastCall(steps=2, effect="partial")
        assert tc.getTurnComputerState() is state1
        tc.resetTurnComputerState()
        assert tc.getTurnComputerState() is None
        state2 = tc.currentTurnComputerState(_scope())
        assert state2 is not state1
        assert state2.fastCalls == 0 and state2.fastSteps == 0
        assert state2.lastEffect == ""

    def test_resetTurnToolMessagesResetsComputerState(self):
        state = tc.currentTurnComputerState(_scope())
        state.recordFastCall(steps=1, effect="confirmed")
        tc.set_turn_identity("hi", "s1")
        tc.reset_turn_tool_messages()
        fresh = tc.currentTurnComputerState(_scope())
        assert fresh is not state and fresh.fastCalls == 0

    def test_crossSessionIsolationWithinContext(self):
        stateA = tc.currentTurnComputerState(_scope("t1", "s1"))
        stateA.recordFastCall(steps=3, effect="partial")
        stateB = tc.currentTurnComputerState(_scope("t2", "s2"))
        assert stateB is not stateA
        assert stateB.fastCalls == 0 and stateB.scope == _scope("t2", "s2")
        # 两个独立 context 副本互不相通
        ctxA = contextvars.copy_context()
        ctxB = contextvars.copy_context()
        tc.resetTurnComputerState()
        sA = ctxA.run(tc.currentTurnComputerState, _scope("ta", "sa"))
        sB = ctxB.run(tc.currentTurnComputerState, _scope("tb", "sb"))
        assert sA is not sB
        assert sA.scope == _scope("ta", "sa") and sB.scope == _scope("tb", "sb")

    @pytest.mark.asyncio
    async def test_concurrentSubtaskSharesObjectReference(self):
        state = tc.currentTurnComputerState(_scope())
        seen = {}

        async def child():
            same = tc.currentTurnComputerState(_scope())
            seen["same"] = same is state
            same.recordFastCall(steps=2, effect="partial")

        await asyncio.create_task(child())
        assert seen["same"] is True
        assert state.fastCalls == 1 and state.fastSteps == 2
        assert state.lastEffect == "partial"

    def test_lookOnlyCounterAndPendingNotice(self):
        state = tc.currentTurnComputerState(_scope())
        state.recordLookOnly()
        state.recordLookOnly()
        assert state.consecutiveLookOnly == 2
        assert state.consumePendingNotice() == ""
        state.recordLookOnly()
        assert state.consecutiveLookOnly == fb.LOOK_ONLY_NOTICE_THRESHOLD
        notice = state.consumePendingNotice()
        assert notice == fb.LOOK_ONLY_NOTICE
        assert state.noticesEmitted == 1
        assert state.consumePendingNotice() == "", "一次性消费"
        state.recordAction()
        assert state.consecutiveLookOnly == 0


class TestAttachTaskState:
    @pytest.mark.asyncio
    async def test_stateFieldsLimitsAndLedgerSource(self):
        ledger_entry = verification_ledger.record(
            "t1", "s1", tool="computer_click",
            actionResult=ar.build("global_input", "unverifiable", delivery="foreground"),
            actionId="a-1",
        )
        assert ledger_entry
        before = tc.currentTurnComputerState(_scope())
        result = {
            "success": True, "batch_effect": "confirmed", "completion": "confirmed",
            "executed_steps": 2, "total_steps": 2, "next_hint": "",
        }
        out = await ts.attachTaskState(
            executor=_FakeExec(), result=result, plan=None,
            tenantId="t1", sessionKey="s1", ledgerSessionKey="s1",
        )
        assert out is result
        state = out["state"]
        assert state == {
            "remaining_fast_calls": fb.MAX_FAST_CALLS_PER_TURN - 1,
            "remaining_steps": fb.MAX_FAST_STEPS_PER_TURN - 2,
            "unverified_actions": 1,
            "stall": state["stall"],
            "last_effect": "confirmed",
            "repeated_failure": 0,
        }
        assert set(state["stall"]) == {"enabled", "streak", "signal", "last"}
        assert state["unverified_actions"] == verification_ledger.count("t1", "s1")
        assert before.fastCalls == 1 and before.fastSteps == 2
        assert before.lastEffect == "confirmed"
        assert before.scope == _scope()

    @pytest.mark.asyncio
    async def test_envOffLeavesResultUnchanged(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_CU_TASK_STATE", "off")
        result = {"success": True, "batch_effect": "confirmed", "next_hint": ""}
        out = await ts.attachTaskState(
            executor=_FakeExec(), result=result, plan=None,
            tenantId="t1", sessionKey="s1",
        )
        assert out is result
        assert "state" not in out
        assert tc.getTurnComputerState() is None

    @pytest.mark.asyncio
    async def test_missingScopeSkipsStateNotCrash(self):
        result = {"success": True, "batch_effect": "confirmed", "next_hint": ""}
        out = await ts.attachTaskState(
            executor=_FakeExec(), result=result, plan=None, tenantId="", sessionKey="",
        )
        assert out is result and "state" not in out

    @pytest.mark.asyncio
    async def test_repeatedFailureNoticeAndDeciderKeepContract(self, monkeypatch):
        called = []

        async def fakeAdvice(question, context, **kwargs):
            called.append((question, context))
            return {"question": question, "answer": "yes", "hint": "快判定建议：换策略",
                    "source": "rules"}

        monkeypatch.setattr(fd, "adviseFastDecision", fakeAdvice)
        lock = threading.RLock()
        ex = _FakeExec(tenant_lock=lock)
        ex._retryLedger = {"fp1": {"state": "suppressed"}}
        result = {
            "success": False, "batch_effect": "suspected_noop",
            "completion": "suspected_noop", "stop_reason": "suspected_noop",
            "executed_steps": 1, "total_steps": 1,
            "action_result": ar.build(
                "global_input", "suspected_noop", delivery="foreground", retry="reobserve"
            ),
            "next_hint": "未见变化，勿重放",
        }
        originalAr = dict(result["action_result"])
        out = await ts.attachTaskState(
            executor=ex, result=result, plan=None,
            tenantId="t1", sessionKey="s1", ledgerSessionKey="s1",
        )
        assert out["state"]["repeated_failure"] == 2
        assert fb.REPEATED_FAILURE_NOTICE in out["next_hint"]
        assert "快判定建议：换策略" in out["next_hint"]
        assert called and called[0][0] == "needs_replan"
        assert out["action_result"] == originalAr, "不得覆盖 action_result"
        assert tc.getTurnComputerState().noticesEmitted == 1

    @pytest.mark.asyncio
    async def test_lookOnlyNoticeFromWaitOnlyBatchAndToolCounter(self, monkeypatch):
        # 只读观察工具 3 次 → 下一次 computer_fast 结果 next_hint 带确定性文案
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        tc.set_turn_identity("observe", "s1")
        monkeypatch.setattr(
            "neurova.computer_use.runtime_policy.desktopReadOnlyTools",
            lambda: frozenset({"computer_screenshot"}),
        )
        ts.noteComputerTool("computer_screenshot")
        ts.noteComputerTool("computer_screenshot")
        ts.noteComputerTool("computer_screenshot")
        state = tc.getTurnComputerState()
        assert state is not None and state.consecutiveLookOnly == 3

        async def fakeAdvice(question, context, **kwargs):
            return {"question": question, "answer": "yes", "hint": "", "source": "rules"}

        monkeypatch.setattr(fd, "adviseFastDecision", fakeAdvice)
        result = {"success": True, "batch_effect": "confirmed", "next_hint": ""}
        out = await ts.attachTaskState(
            executor=_FakeExec(), result=result, plan=None,
            tenantId="t1", sessionKey="s1",
        )
        assert fb.LOOK_ONLY_NOTICE in out["next_hint"]
        assert state.noticesEmitted == 1
        assert state.consecutiveLookOnly == 0, "动作批清零只看不做连击"
        ts.noteComputerTool("computer_click")
        assert state.consecutiveLookOnly == 0

    @pytest.mark.asyncio
    async def test_bindInParentSharesObjectWithChildTask(self, monkeypatch):
        """ToolCoordinator 子任务首次创建只会写副本：父上下文须先预绑定。"""
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        tc.set_turn_identity("hi", "s1")
        bound = ts.bindTurnComputerState()
        assert bound is not None and bound.scope == _scope()
        seen = {}

        async def childTool():
            state = tc.currentTurnComputerState(_scope())
            seen["same"] = state is bound
            state.recordFastCall(steps=1, effect="confirmed")

        await asyncio.create_task(childTool())
        assert seen["same"] is True
        assert bound.fastCalls == 1 and bound.lastEffect == "confirmed"

    @pytest.mark.asyncio
    async def test_waitOnlyBatchCountsLookOnly(self, monkeypatch):
        async def fakeAdvice(question, context, **kwargs):
            return {"question": question, "answer": "no", "hint": "", "source": "rules"}

        monkeypatch.setattr(fd, "adviseFastDecision", fakeAdvice)
        plan = fb.validateFastPlan(
            {"anchor": {"action": "wait", "condition": "stable"}, "followups": []},
            sessionKey="s1", maxFollowups=0,
        )
        for idx in range(fb.LOOK_ONLY_NOTICE_THRESHOLD):
            result = {"success": True, "batch_effect": "confirmed", "next_hint": ""}
            out = await ts.attachTaskState(
                executor=_FakeExec(), result=result, plan=plan,
                tenantId="t1", sessionKey="s1",
            )
        state = tc.currentTurnComputerState(_scope())
        assert state.consecutiveLookOnly == fb.LOOK_ONLY_NOTICE_THRESHOLD
        assert fb.LOOK_ONLY_NOTICE in out["next_hint"]

    @pytest.mark.asyncio
    async def test_stallSnapshotUsesExistingGuard(self, monkeypatch):
        import io

        from PIL import Image

        guard = StallGuard(window=2, enabled=True)
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), (10, 20, 30)).save(buf, format="PNG")
        png = buf.getvalue()
        guard.markAction()
        guard.observe(png)  # 首帧 streak=1
        guard.markAction()
        signal = guard.observe(png)  # 无变化 streak=2 → signal
        assert signal and signal["stall"] is True
        monkeypatch.setattr(
            "neurova.computer_use.get_computer_use_manager",
            lambda: SimpleNamespace(stallGuard=lambda: guard),
        )
        out = await ts.attachTaskState(
            executor=_FakeExec(), result={"success": True, "batch_effect": "confirmed"},
            plan=None, tenantId="t1", sessionKey="s1",
        )
        assert out["state"]["stall"]["signal"] is True
        assert out["state"]["stall"]["streak"] == 0
        assert out["state"]["stall"]["last"]["stall"] is True

    @pytest.mark.asyncio
    async def test_journalRecentFailuresCountedWhenRetryGateEmpty(self, monkeypatch):
        class _Journal:
            def recentEntries(self, **kwargs):
                return [
                    {"tool_name": "computer_fast", "status": "failed"},
                    {"tool_name": "computer_fast", "status": "unknown"},
                    {"tool_name": "computer_fast", "status": "succeeded"},
                ]

        monkeypatch.setattr(
            "neurova.core.tool_call_journal.get_tool_call_journal", lambda: _Journal()
        )

        async def fakeAdvice(question, context, **kwargs):
            return {"question": question, "answer": "yes", "hint": "", "source": "rules"}

        monkeypatch.setattr(fd, "adviseFastDecision", fakeAdvice)
        out = await ts.attachTaskState(
            executor=_FakeExec(), result={"success": False, "batch_effect": "unverifiable"},
            plan=None, tenantId="t1", sessionKey="s1",
        )
        # 前两次连续失败 + 本次失败 = 3
        assert out["state"]["repeated_failure"] == 3

    @pytest.mark.asyncio
    async def test_stateSummaryReflectsSameCounters(self):
        state = tc.currentTurnComputerState(_scope())
        state.recordFastCall(steps=2, effect="partial")
        summary = ts.stateSummary("t1", "s1")
        assert summary["enabled"] is True and summary["active"] is True
        assert summary["fast_calls"] == 1 and summary["fast_steps"] == 2
        assert summary["remaining_fast_calls"] == fb.MAX_FAST_CALLS_PER_TURN - 1
        assert summary["last_effect"] == "partial"
        other = ts.stateSummary("t2", "s1")
        assert other["active"] is False and other["fast_calls"] == 0


class TestFastBatchStateIntegration:
    @pytest.mark.asyncio
    async def test_runFastPlanAttachesStateAndAccumulates(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "off")
        monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "off")
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
        monkeypatch.setattr("neurova.computer_use.runtime_policy.get_runtime_mode", lambda: "full")
        monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
        from neurova.computer_use import user_activity

        monkeypatch.setattr(user_activity, "lastInputAgeSeconds", lambda **kw: 999.0)
        monkeypatch.setattr(user_activity, "foregroundWindowTitle", lambda: "Idle")
        da.resetIssuedForTest()
        plan = fb.validateFastPlan(
            {"anchor": {"action": "type", "text": "hi"}, "followups": []},
            sessionKey="s1", maxFollowups=0,
        )
        for idx in range(2):
            tok = _bind(plan)
            try:
                out = await se.runFastPlan(
                    _FakeExec(), plan, decision=_decision(), tenantId="t1", sessionKey="s1"
                )
            finally:
                da.resetPlanAuthorization(tok)
            assert "state" in out
            assert out["state"]["remaining_fast_calls"] == fb.MAX_FAST_CALLS_PER_TURN - (idx + 1)
            assert out["state"]["last_effect"] == "confirmed"
        assert tc.getTurnComputerState().fastCalls == 2


class TestFastDecider:
    def test_ruleAnswersClosedVocabulary(self):
        assert fd.ruleDecide("step_done", {
            "success": True, "batch_effect": "confirmed",
        })["answer"] == "yes"
        assert fd.ruleDecide("step_done", {
            "success": True, "batch_effect": "partial",
        })["answer"] == "no"
        assert fd.ruleDecide("needs_replan", {
            "stop_reason": "suspected_noop",
        })["answer"] == "yes"
        assert fd.ruleDecide("needs_replan", {
            "success": True, "batch_effect": "confirmed",
        })["answer"] == "no"
        assert fd.ruleDecide("risk", {"signals": ["delete"]})["answer"] == "check"
        assert fd.ruleDecide("risk", {})["answer"] == "low"
        with pytest.raises(ValueError):
            fd.ruleDecide("bogus", {})

    @pytest.mark.asyncio
    async def test_modelPathUsedWhenCallerReturnsValidJson(self):
        seen = []

        async def caller(messages, timeout):
            seen.append((messages, timeout))
            return '{"answer": "yes", "hint": "model-hint"}'

        out = await fd.adviseFastDecision(
            "needs_replan", {"stop_reason": "suspected_noop"},
            modelCaller=caller, timeout_s=0.5,
        )
        assert out["source"] == "model"
        assert out["answer"] == "yes" and out["hint"] == "model-hint"
        assert seen and seen[0][1] == 0.5
        assert "stop_reason" in seen[0][0][1]["content"]

    @pytest.mark.asyncio
    async def test_timeoutFailsSoftToRules(self):
        async def slow(messages, timeout):
            await asyncio.sleep(1.0)
            return '{"answer":"yes"}'

        out = await fd.adviseFastDecision(
            "step_done", {"success": True, "batch_effect": "partial"},
            modelCaller=slow, timeout_s=0.01,
        )
        assert out["source"] == "fallback"
        assert out["answer"] == "no"
        assert out["fallback_reason"] == "TimeoutError"

    @pytest.mark.asyncio
    async def test_invalidAnswerFailsSoftToRules(self):
        async def caller(messages, timeout):
            return "not json at all"

        out = await fd.adviseFastDecision(
            "risk", {"signals": ["pay"]}, modelCaller=caller, timeout_s=0.2,
        )
        assert out["source"] == "fallback"
        assert out["answer"] == "check"

    @pytest.mark.asyncio
    async def test_autoSelectsExistingRouterAndClient(self, monkeypatch):
        calls = []

        class _FakeClient:
            async def chat(self, messages, model=None, provider_id=None, **kw):
                calls.append((model, provider_id))
                return {"success": True, "response": '{"answer":"yes","hint":""}'}

        monkeypatch.setattr(
            "neurova.llm.llm_router.select_model_for_request",
            lambda request_type: SimpleNamespace(model="fast-m", provider_id="p1"),
        )
        monkeypatch.setattr(
            "neurova.llm.multi_model_client.get_multi_model_client",
            lambda *a, **k: _FakeClient(),
        )
        out = await fd.adviseFastDecision(
            "needs_replan", {"stop_reason": "step_failed"}, timeout_s=0.5,
        )
        assert out["source"] == "model" and out["answer"] == "yes"
        assert calls == [("fast-m", "p1")]

    @pytest.mark.asyncio
    async def test_noModelAvailableFailsSoftToRules(self, monkeypatch):
        monkeypatch.setattr(
            "neurova.llm.llm_router.select_model_for_request",
            lambda request_type: None,
        )
        out = await fd.adviseFastDecision("step_done", {"success": True}, timeout_s=0.5)
        assert out["source"] == "fallback"
        assert out["fallback_reason"] == "RuntimeError"
        assert out["answer"] == "no"

    @pytest.mark.asyncio
    async def test_perTurnBudgetCapsModelCalls(self):
        state = tc.currentTurnComputerState(_scope())
        calls = []

        async def caller(messages, timeout):
            calls.append(1)
            return '{"answer":"no"}'

        for _ in range(fb.FAST_DECIDER_MAX_CALLS_PER_TURN + 1):
            out = await fd.adviseFastDecision(
                "step_done", {"success": True}, modelCaller=caller, state=state, timeout_s=0.2,
            )
        assert len(calls) == fb.FAST_DECIDER_MAX_CALLS_PER_TURN
        assert out["source"] == "rules" and out["budget_exhausted"] is True
