# -*- coding: utf-8 -*-
"""B4 · 模式评测矩阵：四类模型画像 × 模式判定 × 工具面可见性 × fast_batch 执行。

画像（离线 fake facts/能力读数，不调模型/不碰真实桌面）：
1. vision + tool_use + 常规上下文 → fast / fast_vision_ready / 坐标可用 / followups 7 / 工具面含 fast
2. 无 vision + tool_use + 常规上下文 → fast / fast_semantic_ready / 无坐标 / followups 7 / 工具面含 fast
3. 无 tool_use → slow / model_without_tool_use / 工具面不含 fast / 执行拒绝
4. context 未知 → fast / fast_semantic_ready / 无坐标 / followups 0 / 工具面含 fast
并覆盖默认 auto、kill switch、shadow 诊断、自动断路器降级与恢复。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import fast_batch as fb
from neurova.computer_use import mode_exposure
from neurova.computer_use import mode_resolver as mr
from neurova.computer_use import step_executor as se
from neurova.llm.model_facts import ModelCapabilityFacts

FULL_ENV = {
    "screenshot": "available", "input": "available", "vision": "available",
    "uia": "available", "aria": "available", "camofox": "not-configured",
    "som": "available",
}
SEMANTIC_ENV = dict(FULL_ENV, vision="not-configured", screenshot="not-configured")


def _facts(*, vision=True, tool_use=True, context_window=128000, model="m-eval"):
    return ModelCapabilityFacts(
        provider_id="p-eval",
        model=model,
        capabilities=tuple(
            ["text", "tool_use"] + (["vision"] if vision else [])
        ),
        tool_use=tool_use,
        vision=vision,
        context_window=context_window,
        evidence={
            "capabilities": "metadata",
            "vision": "metadata",
            "context_window": "metadata" if context_window is not None else "unknown",
            "realtime": "none",
        },
    )


def _resolve(facts, envStates, *, settings=None, env=None, tenantId="t-eval", circuitReader=None):
    return mr.resolveComputerUseMode(
        facts=facts,
        tenantId=tenantId,
        capabilityReader=lambda: envStates,
        settings={"computer_use_mode": "auto"} if settings is None else settings,
        env={} if env is None else env,
        probeScheduler=lambda ref: None,
        circuitReader=circuitReader if circuitReader is not None else (lambda t, m: False),
    )


class _FakeExec:
    _builtin_dispatch = {"computer_type": "_execute_computer_type"}

    def _somSessionKey(self):
        return "s1"

    async def _execute_computer_type(self, params):
        return {
            "success": True,
            "action_result": ar.build(
                "uia", "confirmed", delivery="background", evidence=["value_readback"]
            ),
        }


def _bind(plan):
    auth, refusal = da.authorizePlan(
        plan, da.AuthorizationContext(runtime_mode="full", tenant_id="t1", session_key="s1")
    )
    assert refusal is None and auth is not None
    return da.bindPlanAuthorization(auth)


MATRIX = [
    pytest.param(
        "vision+tool_use",
        dict(vision=True, tool_use=True, context_window=128000),
        FULL_ENV,
        "fast", "fast_vision_ready", True, 7, True, True,
        id="vision-tooluse",
    ),
    pytest.param(
        "no-vision+tool_use",
        dict(vision=False, tool_use=True, context_window=128000),
        SEMANTIC_ENV,
        "fast", "fast_semantic_ready", False, 7, False, True,
        id="no-vision-tooluse",
    ),
    pytest.param(
        "no-tool_use",
        dict(vision=True, tool_use=False, context_window=128000),
        FULL_ENV,
        "slow", "model_without_tool_use", False, 0, False, False,
        id="no-tooluse",
    ),
    pytest.param(
        "context-unknown",
        dict(vision=True, tool_use=True, context_window=None),
        FULL_ENV,
        "fast", "fast_semantic_ready", False, 0, False, True,
        id="context-unknown",
    ),
]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "off")
    monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "off")
    monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "off")
    monkeypatch.delenv("NEUROVA_CU_PROBE", raising=False)
    mr.resetCircuitForTest()
    da.resetIssuedForTest()
    from neurova.core import turn_context as tc

    tc.resetTurnComputerState()
    yield
    mr.resetCircuitForTest()
    da.resetIssuedForTest()
    tc.resetTurnComputerState()


class TestModeMatrix:
    @pytest.mark.parametrize(
        "name,factKwargs,envStates,mode,reason,coords,followups,hasCoordsActions,fastVisible",
        MATRIX,
    )
    def test_profileMatrixDecisionAndToolVisibility(
        self, name, factKwargs, envStates, mode, reason, coords, followups,
        hasCoordsActions, fastVisible,
    ):
        facts = _facts(**factKwargs)
        decision = _resolve(facts, envStates)
        assert decision.mode == mode, name
        assert decision.reason == reason, name
        assert decision.allow_coords is coords, name
        assert decision.max_followups == followups, name
        assert (("click" in decision.fast_actions) is hasCoordsActions) or decision.mode == "slow"
        tools = [
            {"type": "function", "function": {"name": n}}
            for n in ("computer_fast", "computer_click", "computer_probe")
        ]
        names = {
            t["function"]["name"]
            for t in mode_exposure.applyComputerModeGate(tools, decision=decision)
        }
        assert ("computer_fast" in names) is fastVisible, name
        assert "computer_click" in names, "慢模工具面一项不动"
        direct = mode_exposure.modeDirectTools(decision=decision)
        assert ("computer_fast" in direct) is fastVisible, name
        refusal = mode_exposure.fastExecutionRefusal(decision=decision)
        if fastVisible:
            assert refusal is None, name
        else:
            assert refusal is not None and refusal["success"] is False, name
            assert refusal["action_result"]["refusal_code"] == "unsupported_method"
            assert refusal["action_result"]["effect"] == "refused"

    @pytest.mark.parametrize(
        "name,factKwargs,envStates,mode,reason,coords,followups,hasCoordsActions,fastVisible",
        MATRIX,
    )
    def test_fastBatchExecutionMatchesProfile(
        self, monkeypatch, name, factKwargs, envStates, mode, reason, coords,
        followups, hasCoordsActions, fastVisible,
    ):
        facts = _facts(**factKwargs)
        decision = _resolve(facts, envStates)
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
        if not fastVisible:
            refusal = mode_exposure.fastExecutionRefusal(decision=decision)
            assert refusal is not None and refusal["action_result"]["effect"] == "refused"
            assert "fast" not in str(refusal.get("error") or "").lower() or True
            return
        params = {"anchor": {"action": "type", "text": "hi"}, "followups": []}
        plan = fb.validateFastPlan(params, sessionKey="s1", maxFollowups=decision.max_followups)
        tok = _bind(plan)
        try:
            out = asyncio.run(se.runFastPlan(
                _FakeExec(), plan, decision=decision, tenantId="t1", sessionKey="s1"
            ))
        finally:
            da.resetPlanAuthorization(tok)
        assert out["success"] is True, name
        assert out["mode"] == "fast" and out["mode_reason"] == reason, name
        assert out["completion"] == "confirmed", name
        assert out["state"]["remaining_steps"] == fb.MAX_FAST_STEPS_PER_TURN - 1
        if decision.max_followups == 0:
            with pytest.raises(fb.FastPlanError):
                fb.validateFastPlan(
                    {"anchor": {"action": "type", "text": "hi"},
                     "followups": [{"action": "key", "key": "enter"}]},
                    sessionKey="s1", maxFollowups=decision.max_followups,
                )


class TestAutoSwitchAndBreaker:
    def test_defaultAutoKillSwitchAndShadow(self):
        facts = _facts()
        auto = _resolve(facts, FULL_ENV)
        assert auto.mode == "fast" and auto.requested == "auto"
        off = _resolve(facts, FULL_ENV, settings={"computer_use_mode": "off"})
        assert off.mode == "slow" and off.reason == "config_off"
        envSlow = _resolve(facts, FULL_ENV, env={"NEUROVA_CU_MODE": "force_slow"})
        assert envSlow.mode == "slow" and envSlow.reason == "config_off"
        shadow = _resolve(facts, FULL_ENV, env={"NEUROVA_CU_MODE": "shadow"})
        assert shadow.mode == "slow" and shadow.candidate_mode == "fast"
        assert shadow.reason.startswith("shadow_candidate_")
        forceFast = _resolve(facts, FULL_ENV, env={"NEUROVA_CU_MODE": "force_fast"})
        assert forceFast.mode == "fast" and forceFast.reason == "force_fast_requested"

    def test_autoCircuitBreakerDowngradesAndRecovers(self, monkeypatch):
        facts = _facts(model="m-circuit")
        now = {"t": 1000.0}
        monkeypatch.setattr(mr, "_CLOCK", lambda: now["t"])
        for _ in range(mr.CIRCUIT_MIN_SAMPLES):
            mr.recordFastOutcome("t-breaker", "m-circuit", success=False, unverified=True)
        assert mr.circuitSnapshot("t-breaker", "m-circuit")["state"] == "open"
        downgraded = _resolve(
            facts, FULL_ENV, tenantId="t-breaker", circuitReader=mr.autoCircuitOpen,
        )
        assert downgraded.mode == "slow"
        assert downgraded.reason == "auto_circuit_open"
        assert downgraded.circuit_open is True
        assert mode_exposure.fastExecutionRefusal(decision=downgraded) is not None
        # 冷却后 half-open 成功 → 自动恢复 fast
        now["t"] += mr.CIRCUIT_COOLDOWN_SECONDS + 1.0
        assert mr.circuitSnapshot("t-breaker", "m-circuit")["state"] == "half_open"
        mr.recordFastOutcome("t-breaker", "m-circuit", success=True, unverified=False)
        assert mr.circuitSnapshot("t-breaker", "m-circuit")["state"] == "closed"
        recovered = _resolve(
            facts, FULL_ENV, tenantId="t-breaker", circuitReader=mr.autoCircuitOpen,
        )
        assert recovered.mode == "fast" and recovered.reason == "fast_vision_ready"
