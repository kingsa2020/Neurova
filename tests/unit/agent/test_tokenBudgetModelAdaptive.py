# -*- coding: utf-8 -*-
"""累计 token 预算按模型能力/窗口自适应（2026-12-24 用户拍板）。

根因（2026-12-23 kai 会话 incident）：
- `TokenBudgetGate` 只读档位固定值（lite=40000 / standard=100000 / heavy=200000），
  不读所选模型的上下文窗口；任务级分类器把短句判成 lite 后，262144 窗口模型的
  首轮 prompt（48700 token）单次就超过 40000，第一轮工具后必被终止。
- 现按所选模型能力（窗口 + 模态）派生累计预算下限，与配置基准取 max（只抬高不压低）：
  adaptive = context_window × profile_factor(lite 1 / standard 2 / heavy 4)
             + capabilityTokenAllowance(capabilities)。
  窗口未知时保持配置基准（fail-safe）。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.agent.gates import StopAction


class TestAdaptiveTokenBudgetResolution:
    def testScalesWithWindowAndProfileFactor(self):
        from neurova.security.agent_limits_settings import resolveAdaptiveTokenBudget

        # 262144 窗口 + vision：lite/standard/heavy = 1×/2×/4× + 16000
        assert resolveAdaptiveTokenBudget(
            40000, profile="lite", context_window=262144,
            capabilities=("text", "vision"),
        ) == 262144 * 1 + 16000
        assert resolveAdaptiveTokenBudget(
            100000, profile="standard", context_window=262144,
            capabilities=("text", "vision"),
        ) == 262144 * 2 + 16000
        assert resolveAdaptiveTokenBudget(
            200000, profile="heavy", context_window=262144,
            capabilities=("text", "vision"),
        ) == 262144 * 4 + 16000

    def testKeepsConfiguredBaseWhenLargerThanAdaptiveFloor(self):
        from neurova.security.agent_limits_settings import resolveAdaptiveTokenBudget

        assert resolveAdaptiveTokenBudget(
            10_000_000, profile="standard", context_window=262144,
            capabilities=("text",),
        ) == 10_000_000

    def testUnknownWindowKeepsConfiguredBase(self):
        from neurova.security.agent_limits_settings import resolveAdaptiveTokenBudget

        for window in (None, 0, -1):
            assert resolveAdaptiveTokenBudget(
                40000, profile="lite", context_window=window, capabilities=("vision",)
            ) == 40000

    def testClampsToLegalDomain(self):
        from neurova.security.agent_limits_settings import (
            MAX_TOKEN_BUDGET,
            resolveAdaptiveTokenBudget,
        )

        assert resolveAdaptiveTokenBudget(
            40000, profile="heavy", context_window=100_000_000
        ) == MAX_TOKEN_BUDGET

    def testCapabilityAllowanceSingleSource(self):
        from neurova.llm.model_limits import capabilityTokenAllowance

        assert capabilityTokenAllowance(("text",)) == 0
        assert capabilityTokenAllowance(("text", "vision")) == 16000
        assert capabilityTokenAllowance(("audio", "video", "multimodal")) == 8000 + 32000 + 16000
        # 大小写 / None / 未知能力不炸
        assert capabilityTokenAllowance(("VISION", None, "unknown")) == 16000


def _fakeAgent():
    client = SimpleNamespace(
        model="probe-window-model",
        provider_id="probe-provider",
        config=SimpleNamespace(model="probe-window-model"),
    )
    return SimpleNamespace(
        llm_client=client,
        config=SimpleNamespace(name="adaptive-probe", agent_id="adaptive-probe-id"),
        _tool_messages_list=[],
        skill_registry=None,
        tool_router=None,
    )


def _patchModelFacts(monkeypatch, *, window, capabilities=("text", "vision")):
    import neurova.llm.model_facts as modelFacts

    ref = modelFacts.ModelRef(
        provider_id="probe-provider", model="probe-window-model", source="agent"
    )
    facts = modelFacts.ModelCapabilityFacts(
        provider_id="probe-provider",
        model="probe-window-model",
        capabilities=tuple(capabilities),
        context_window=window,
    )
    monkeypatch.setattr(modelFacts, "resolveActiveModel", lambda agent=None, **kw: ref)
    monkeypatch.setattr(modelFacts, "modelCapabilityFacts", lambda r, **kw: facts)


def _tokenBudgetGate(loop):
    from neurova.agent.gates import TokenBudgetGate

    for gate in loop._buildGateRunner().gates:
        if isinstance(gate, TokenBudgetGate):
            return gate
    raise AssertionError("装配结果里没有 TokenBudgetGate")


class TestAssembledTokenBudgetAdaptsToModel:
    def testKaiIncidentLiteRoundNowBypasses(self, monkeypatch):
        """incident 复现：262144 窗口 + lite，首轮 49291 token 不再被 40000 砍断。"""
        from neurova.agent.loops.openai_loop import OpenAILoop
        from neurova.agent.turn_profile import clearTurnProfile, setTurnProfile

        monkeypatch.delenv("NEUROVA_EXEC_PROFILE", raising=False)
        monkeypatch.delenv("NEUROVA_AGENT_TOKEN_BUDGET", raising=False)
        _patchModelFacts(monkeypatch, window=262144)
        setTurnProfile("lite")
        try:
            loop = OpenAILoop(_fakeAgent())
            gate = _tokenBudgetGate(loop)
        finally:
            clearTurnProfile()

        assert gate.max_tokens == 262144 + 16000, (
            f"lite 档应按窗口×1 + vision 附加自适应，实际 {gate.max_tokens}"
        )
        # incident 首轮累计 48700 + 591 = 49291，旧 40000 会 TERMINATE
        decision = gate.check({"round_usage": {"total_tokens": 49291}})
        assert decision.action is StopAction.BYPASS
        # 达到自适应上限仍要终止（门控没被废掉）
        decision2 = gate.check({"round_usage": {"total_tokens": gate.max_tokens}})
        assert decision2.action is StopAction.TERMINATE

    def testUnknownWindowKeepsProfileBaseline(self, monkeypatch):
        from neurova.agent.loops.openai_loop import OpenAILoop
        from neurova.agent.turn_profile import clearTurnProfile, setTurnProfile

        monkeypatch.delenv("NEUROVA_EXEC_PROFILE", raising=False)
        monkeypatch.delenv("NEUROVA_AGENT_TOKEN_BUDGET", raising=False)
        _patchModelFacts(monkeypatch, window=None)
        setTurnProfile("lite")
        try:
            loop = OpenAILoop(_fakeAgent())
            gate = _tokenBudgetGate(loop)
        finally:
            clearTurnProfile()

        assert gate.max_tokens == 40000

    def testStandardProfileAlsoAdaptsToLargeWindow(self, monkeypatch):
        from neurova.agent.loops.openai_loop import OpenAILoop
        from neurova.agent.turn_profile import clearTurnProfile, setTurnProfile

        monkeypatch.delenv("NEUROVA_EXEC_PROFILE", raising=False)
        monkeypatch.delenv("NEUROVA_AGENT_TOKEN_BUDGET", raising=False)
        _patchModelFacts(monkeypatch, window=128000, capabilities=("text",))
        setTurnProfile("standard")
        try:
            loop = OpenAILoop(_fakeAgent())
            gate = _tokenBudgetGate(loop)
        finally:
            clearTurnProfile()

        assert gate.max_tokens == 128000 * 2
