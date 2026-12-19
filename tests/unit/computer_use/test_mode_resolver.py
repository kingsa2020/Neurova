# -*- coding: utf-8 -*-
"""A1 · 模型能力画像与模式解析器（快慢双模地基，无动作行为改变）。

覆盖契约（计划 §3 + A1 红→绿清单）：
- 组合矩阵：vision+tool_use+16k→fast；无 vision→semantic fast；无 tool_use→slow；
  上下文极小→maxFollowups=0、短→2、常规→7、未知→保守 0 且自动排探测；
- 元数据优先于探测/预设/名称推断（单源 model_facts）；
- 环境能力三态：vision 读数 not-configured/unknown 时不放坐标动作；
- 默认 auto 自动启用 fast（无需手动开关）；off/force_slow/force_fast 覆盖；
- auto 模型经共享模型解析（auto_selector）再套能力矩阵；
- mode_reason 恒非空；不新增能力词表（CAPABILITY_ORDER 原样）；
- 单源同步：改 model_facts 单源，模式解析与视觉路由读数一起变；
- 自动断路器：(tenant, model) 失败/未核实率超阈值降 slow，冷却后自动恢复。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.computer_use import mode_resolver as mr
from neurova.llm import model_facts as mf


def _facts(**overrides):
    base = dict(
        provider_id="p1",
        model="vision-model",
        capabilities=("text", "tool_use", "vision"),
        tool_use=True,
        vision=True,
        context_window=128_000,
        realtime=False,
        evidence={"capabilities": "metadata", "vision": "metadata",
                  "context_window": "metadata", "realtime": "none"},
    )
    base.update(overrides)
    return mf.ModelCapabilityFacts(**base)


def _envReader(**states):
    base = {
        "screenshot": "available",
        "input": "available",
        "uia": "available",
        "aria": "available",
        "vision": "available",
    }
    base.update(states)
    return lambda: dict(base)


@pytest.fixture(autouse=True)
def _resetBreaker():
    mr.resetCircuitForTest()
    yield
    mr.resetCircuitForTest()


class TestModeMatrix:
    def test_visionToolUse16kIsFast(self):
        decision = mr.resolveComputerUseMode(
            facts=_facts(context_window=16_000),
            capabilityReader=_envReader(),
            settings={"computer_use_mode": "auto"},
            env={},
            tenantId="t1",
        )
        assert decision.mode == "fast"
        assert decision.eligible is True
        assert decision.reason
        assert "click" in decision.fast_actions
        assert decision.max_followups == 2

    def test_noVisionFallsToSemanticFast(self):
        decision = mr.resolveComputerUseMode(
            facts=_facts(vision=False, capabilities=("text", "tool_use")),
            capabilityReader=_envReader(vision="not-configured"),
            settings={"computer_use_mode": "auto"},
            env={},
            tenantId="t1",
        )
        assert decision.mode == "fast"
        assert decision.reason == "fast_semantic_ready"
        actions = set(decision.fast_actions)
        # 语义子集在；坐标/视觉动作不在
        assert {"click_element", "set_value", "type", "key", "paste", "wait", "open"} <= actions
        assert not ({"click", "click_mark", "click_text", "scroll", "drag"} & actions)
        assert decision.allow_coords is False

    def test_noToolUseIsSlow(self):
        decision = mr.resolveComputerUseMode(
            facts=_facts(tool_use=False, capabilities=("text", "vision")),
            capabilityReader=_envReader(),
            settings={"computer_use_mode": "auto"},
            env={},
            tenantId="t1",
        )
        assert decision.mode == "slow"
        assert decision.eligible is False
        assert decision.reason == "model_without_tool_use"
        assert decision.fast_actions == ()

    @pytest.mark.parametrize(
        "window,expectedFollowups,expectedCoords",
        [(4096, 0, False), (16384, 2, True), (128000, 7, True), (None, 0, False)],
    )
    def test_contextWindowScalesFollowupsAutomatically(
        self, window, expectedFollowups, expectedCoords
    ):
        decision = mr.resolveComputerUseMode(
            facts=_facts(context_window=window),
            capabilityReader=_envReader(),
            settings={"computer_use_mode": "auto"},
            env={},
            tenantId="t1",
        )
        assert decision.mode == "fast"
        assert decision.max_followups == expectedFollowups
        assert decision.allow_coords is expectedCoords

    def test_unknownContextStillFastButSingleAnchorAndSchedulesProbe(self):
        scheduled = []
        decision = mr.resolveComputerUseMode(
            facts=_facts(
                context_window=None,
                evidence={"capabilities": "name", "context_window": "unknown"},
            ),
            capabilityReader=_envReader(),
            settings={"computer_use_mode": "auto"},
            env={},
            tenantId="t1",
            probeScheduler=lambda ref: scheduled.append(ref),
        )
        assert decision.mode == "fast"
        assert decision.max_followups == 0
        assert scheduled, "未知上下文须自动排队探测（无人工触发）"

    def test_visionReadingNotConfiguredRemovesScreenshotActions(self):
        for state in ("not-configured", "unknown", "configured-unreachable"):
            decision = mr.resolveComputerUseMode(
                facts=_facts(vision=True),
                capabilityReader=_envReader(vision=state),
                settings={"computer_use_mode": "auto"},
                env={},
                tenantId="t1",
            )
            actions = set(decision.fast_actions)
            assert not ({"click", "click_mark", "click_text", "scroll", "drag"} & actions), state
            assert decision.allow_coords is False

    def test_modeReasonNeverEmpty(self):
        cases = [
            dict(facts=_facts()),
            dict(facts=_facts(tool_use=False)),
            dict(facts=None),
            dict(facts=_facts()),
        ]
        envs = [{}, {}, {}, {"NEUROVA_CU_MODE": "off"}]
        for case, env in zip(cases, envs):
            decision = mr.resolveComputerUseMode(
                capabilityReader=_envReader(),
                settings={"computer_use_mode": "auto"},
                env=env,
                tenantId="t1",
                **case,
            )
            assert decision.reason, (case, env)


class TestRequestedMode:
    def test_defaultAutoEnablesFastWithoutManualSwitch(self):
        decision = mr.resolveComputerUseMode(
            facts=_facts(),
            capabilityReader=_envReader(),
            settings={"computer_use_mode": "auto"},
            env={},
            tenantId="t1",
        )
        assert decision.requested == "auto"
        assert decision.mode == "fast"

    def test_offAndForceSlowOverrides(self):
        off = mr.resolveComputerUseMode(
            facts=_facts(), capabilityReader=_envReader(),
            settings={"computer_use_mode": "auto"},
            env={"NEUROVA_CU_MODE": "off"}, tenantId="t1",
        )
        assert (off.mode, off.eligible, off.reason) == ("slow", False, "config_off")
        forced = mr.resolveComputerUseMode(
            facts=_facts(), capabilityReader=_envReader(),
            settings={"computer_use_mode": "force_slow"},
            env={}, tenantId="t1",
        )
        assert (forced.mode, forced.reason) == ("slow", "config_off")

    def test_forceFastNeedsToolUse(self):
        ok = mr.resolveComputerUseMode(
            facts=_facts(), capabilityReader=_envReader(input="not-configured", screenshot="not-configured", uia="not-configured", aria="not-configured"),
            settings={"computer_use_mode": "auto"},
            env={"NEUROVA_CU_MODE": "force_fast"}, tenantId="t1",
        )
        assert ok.mode == "fast"
        bad = mr.resolveComputerUseMode(
            facts=_facts(tool_use=False), capabilityReader=_envReader(),
            settings={"computer_use_mode": "auto"},
            env={"NEUROVA_CU_MODE": "force_fast"}, tenantId="t1",
        )
        assert bad.mode == "slow"
        assert bad.reason == "model_without_tool_use"

    def test_shadowRecordsCandidateButExecutesSlow(self):
        decision = mr.resolveComputerUseMode(
            facts=_facts(), capabilityReader=_envReader(),
            settings={"computer_use_mode": "auto"},
            env={"NEUROVA_CU_MODE": "shadow"}, tenantId="t1",
        )
        assert decision.mode == "slow"
        assert "shadow" in decision.reason
        assert decision.candidate_mode == "fast"

    def test_envOverridesSettings(self):
        assert mr.requestedMode(settings={"computer_use_mode": "force_slow"}, env={"NEUROVA_CU_MODE": "auto"}) == "auto"
        assert mr.requestedMode(settings={"computer_use_mode": "force_slow"}, env={}) == "force_slow"
        assert mr.requestedMode(settings={}, env={}) == "auto"
        assert mr.requestedMode(settings={"computer_use_mode": "bogus"}, env={}) == "auto"


class TestSingleSource:
    def test_capabilityVocabularyIsNotExtended(self):
        from neurova.llm.capability_detector import CAPABILITY_ORDER

        before = list(CAPABILITY_ORDER)
        mr.resolveComputerUseMode(
            facts=_facts(), capabilityReader=_envReader(),
            settings={}, env={}, tenantId="t1",
        )
        assert CAPABILITY_ORDER == before
        assert "realtime" not in CAPABILITY_ORDER

    def test_autoModelGoesThroughSharedSelector(self, monkeypatch):
        from neurova.llm.routing import auto_selector

        seen = {}

        def _pick(*, scope=None, needs_tools=False):
            seen["scope"] = scope
            seen["needs_tools"] = needs_tools
            return ("p-auto", "auto-model")

        monkeypatch.setattr(auto_selector, "resolveAutoChatModel", _pick)
        agent = SimpleNamespace(
            llm_client=SimpleNamespace(model="auto", provider_id="", _scope="tenant-x")
        )
        ref = mf.resolveActiveModel(agent, scope=None)
        assert ref is not None
        assert (ref.provider_id, ref.model, ref.source) == ("p-auto", "auto-model", "auto")
        assert seen["scope"] == "tenant-x"
        assert seen["needs_tools"] is True

    def test_modelFactsSingleSourceFeedsOverlayAndModeResolver(self, monkeypatch):
        """改 model_facts 单源 → 视觉路由判定与模式画像同步变化。"""
        from neurova.llm import llm_routing_overlay as overlay

        provider = SimpleNamespace(
            id="p1", models=["m1"], default_model="m1",
            model_metadata={"m1": {"capabilities": ["text", "tool_use", "vision"]}},
        )

        pm = SimpleNamespace(
            get_provider=lambda pid: provider if pid == "p1" else None,
            list_providers=lambda **kw: [provider],
            get_default_provider=lambda: provider,
        )
        monkeypatch.setattr(mf, "_getProviderManager", lambda: pm)
        assert overlay._model_has_capability(provider, "m1", "vision") is True
        facts_on = mf.modelCapabilityFacts(mf.ModelRef(provider_id="p1", model="m1"))
        assert facts_on.vision is True
        decision_on = mr.resolveComputerUseMode(
            facts=facts_on, capabilityReader=_envReader(), settings={}, env={}, tenantId="t1"
        )
        assert decision_on.mode == "fast"

        provider.model_metadata["m1"] = {"capabilities": ["text", "tool_use"]}
        assert overlay._model_has_capability(provider, "m1", "vision") is False
        facts_off = mf.modelCapabilityFacts(mf.ModelRef(provider_id="p1", model="m1"))
        assert facts_off.vision is False
        decision_off = mr.resolveComputerUseMode(
            facts=facts_off, capabilityReader=_envReader(vision="not-configured"),
            settings={}, env={}, tenantId="t1",
        )
        assert decision_off.reason == "fast_semantic_ready"

    def test_agentLlmClientResolvesThroughModelFacts(self, monkeypatch):
        from neurova.agent_core import AgentLLMClient

        monkeypatch.setattr(
            mf, "resolveActiveModel",
            lambda agent, scope=None, **kw: mf.ModelRef("p-single", "from-single-source", "agent", True),
        )
        client = AgentLLMClient(model="frozen-model", provider_id="p-old", scope="admin")
        model, provider = client._resolve_call_model({})
        assert (model, provider) == ("from-single-source", "p-single")


class TestExternalFacts:
    def test_metadataBeatsPresetAndNameInference(self, monkeypatch):
        provider = SimpleNamespace(
            id="p1", models=["gpt-4o"], default_model="gpt-4o",
            model_metadata={"gpt-4o": {"capabilities": ["text", "tool_use"], "context_window": 64000}},
        )
        pm = SimpleNamespace(
            get_provider=lambda pid: provider if pid == "p1" else None,
            list_providers=lambda **kw: [provider],
            get_default_provider=lambda: provider,
        )
        monkeypatch.setattr(mf, "_getProviderManager", lambda: pm)
        facts = mf.modelCapabilityFacts(mf.ModelRef("p1", "gpt-4o"))
        # gpt-4o 预设有 vision，但显式元数据只列 text/tool_use —— 元数据优先
        assert facts.vision is False
        assert facts.tool_use is True
        assert facts.context_window == 64000
        assert facts.evidence.get("capabilities") == "metadata"

    def test_metadataVisionAndRealtimeFlags(self, monkeypatch):
        provider = SimpleNamespace(
            id="p1", models=["m-live"], default_model="m-live",
            model_metadata={"m-live": {"capabilities": ["text", "tool_use", "vision", "realtime"]}},
        )
        pm = SimpleNamespace(
            get_provider=lambda pid: provider,
            list_providers=lambda **kw: [provider],
            get_default_provider=lambda: provider,
        )
        monkeypatch.setattr(mf, "_getProviderManager", lambda: pm)
        facts = mf.modelCapabilityFacts(mf.ModelRef("p1", "m-live"))
        assert facts.realtime is True
        assert facts.vision is True

    def test_audioVideoUnderstandDoesNotImplyRealtime(self, monkeypatch):
        provider = SimpleNamespace(
            id="p1", models=["gemini-2.0-flash"], default_model="gemini-2.0-flash",
            model_metadata={},
        )
        pm = SimpleNamespace(
            get_provider=lambda pid: provider,
            list_providers=lambda **kw: [provider],
            get_default_provider=lambda: provider,
        )
        monkeypatch.setattr(mf, "_getProviderManager", lambda: pm)
        facts = mf.modelCapabilityFacts(mf.ModelRef("p1", "gemini-2.0-flash"))
        # 预设含 vision/audio/video 理解位，但无实时协议显式声明
        assert facts.vision is True
        assert facts.realtime is False

    def test_presetAndNameInferenceFallbackWhenNoMetadata(self, monkeypatch):
        provider = SimpleNamespace(
            id="p1", models=["deepseek-chat"], default_model="deepseek-chat",
            model_metadata={},
        )
        pm = SimpleNamespace(
            get_provider=lambda pid: provider,
            list_providers=lambda **kw: [provider],
            get_default_provider=lambda: provider,
        )
        monkeypatch.setattr(mf, "_getProviderManager", lambda: pm)
        facts = mf.modelCapabilityFacts(mf.ModelRef("p1", "deepseek-chat"))
        assert facts.tool_use is True
        assert facts.vision is False
        assert facts.context_window == 64000

    def test_learnedCacheBeatsPreset(self, monkeypatch):
        from neurova.llm.model_capability_cache import (
            CAP_SUPPORTS_MULTIMODAL,
            get_capability_cache,
        )

        cache = get_capability_cache()
        key = "p1:gpt-4o"
        cache.learn(key, CAP_SUPPORTS_MULTIMODAL, False)
        try:
            provider = SimpleNamespace(
                id="p1", models=["gpt-4o"], default_model="gpt-4o", model_metadata={},
            )
            pm = SimpleNamespace(
                get_provider=lambda pid: provider,
                list_providers=lambda **kw: [provider],
                get_default_provider=lambda: provider,
            )
            monkeypatch.setattr(mf, "_getProviderManager", lambda: pm)
            facts = mf.modelCapabilityFacts(mf.ModelRef("p1", "gpt-4o"))
            assert facts.vision is False
            assert facts.evidence.get("vision") == "learned"
        finally:
            cache.clear(key)


class TestCircuitBreaker:
    def test_failuresOpenCircuitAndCooldownRecovers(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(mr, "_CLOCK", lambda: now[0])
        for _ in range(mr.CIRCUIT_MIN_SAMPLES):
            mr.recordFastOutcome("t1", "vision-model", success=False)
        assert mr.autoCircuitOpen("t1", "vision-model") is True
        blocked = mr.resolveComputerUseMode(
            facts=_facts(), capabilityReader=_envReader(), settings={}, env={}, tenantId="t1",
        )
        assert blocked.mode == "slow"
        assert blocked.reason == "auto_circuit_open"
        assert blocked.circuit_open is True
        # 冷却期后自动重试 fast（half-open），成功即恢复
        now[0] += mr.CIRCUIT_COOLDOWN_SECONDS + 1
        recovered = mr.resolveComputerUseMode(
            facts=_facts(), capabilityReader=_envReader(), settings={}, env={}, tenantId="t1",
        )
        assert recovered.mode == "fast"
        mr.recordFastOutcome("t1", "vision-model", success=True)
        assert mr.autoCircuitOpen("t1", "vision-model") is False
        assert mr.circuitSnapshot("t1", "vision-model")["state"] == "closed"

    def test_halfOpenFailureReopensAndTenantsIsolated(self, monkeypatch):
        now = [2000.0]
        monkeypatch.setattr(mr, "_CLOCK", lambda: now[0])
        for _ in range(mr.CIRCUIT_MIN_SAMPLES):
            mr.recordFastOutcome("t1", "vision-model", success=False)
        now[0] += mr.CIRCUIT_COOLDOWN_SECONDS + 1
        mr.recordFastOutcome("t1", "vision-model", success=False)
        assert mr.autoCircuitOpen("t1", "vision-model") is True
        assert mr.autoCircuitOpen("t2", "vision-model") is False

    def test_unverifiedRateOpensCircuit(self, monkeypatch):
        now = [3000.0]
        monkeypatch.setattr(mr, "_CLOCK", lambda: now[0])
        for _ in range(mr.CIRCUIT_MIN_SAMPLES):
            mr.recordFastOutcome("t1", "m2", success=True, unverified=True)
        assert mr.autoCircuitOpen("t1", "m2") is True


class TestStatusBlock:
    def test_statusBlockCarriesModeObservability(self):
        block = mr.statusBlock(
            facts=_facts(),
            capabilityReader=_envReader(),
            settings={},
            env={},
            tenantId="t1",
        )
        assert block["mode"] == "fast"
        assert block["reason"]
        assert set(block) >= {
            "mode", "eligible", "reason", "requested", "profile",
            "fast_action_set", "max_followups", "circuit_breaker",
        }
        # 不含密钥/模型内部配置
        assert "api_key" not in repr(block)


class TestAppSettingsDefault:
    def test_advancedDefaultsComputerUseModeIsAuto(self):
        from neurova.core.app_settings import ADVANCED_DEFAULTS

        assert ADVANCED_DEFAULTS.get("computer_use_mode") == "auto"
