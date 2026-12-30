# -*- coding: utf-8 -*-
"""模型上下文窗口单源与预算自适应（2026-12-30）。

根因：context_window 知识源分叉——
- llm_router.resolve_model_context_window 跨全部 provider 子串匹配，可能从别的
  provider 命中一个值；model_facts._contextWindow 只看 active provider 元数据
  再退静态表/preset，4096+source=None 占位被判未知 → 自适应预算跳过，保留固定
  档位基准（40000）。同一条模型出现 1048576 / None / 40000 多套口径。
本文件钉子：provider-aware 单一解析入口、4096 占位回退、跨 provider 规范匹配、
不误匹配更长的版本变体，以及 compaction / LLMClient 输入闸门都消费该入口。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


def _provider(provider_id: str, metadata: dict, *, models=None):
    return SimpleNamespace(
        id=provider_id,
        model_metadata=metadata,
        models=list(models if models is not None else metadata.keys()),
        discovered_models=[],
        default_model=None,
    )


class _PM:
    def __init__(self, providers):
        self._providers = list(providers)

    def list_providers(self):
        return list(self._providers)

    def get_provider(self, provider_id):
        return next((p for p in self._providers if p.id == provider_id), None)


def _patchManagers(monkeypatch, pm):
    import neurova.llm.model_facts as modelFacts
    import neurova.llm.provider_manager as pmModule

    monkeypatch.setattr(pmModule, "get_provider_manager", lambda *a, **k: pm)
    monkeypatch.setattr(modelFacts, "_getProviderManager", lambda: pm)


class TestUnifiedContextWindowResolution:
    def testActiveProviderPlaceholderFallsBackToCanonicalFamily(self, monkeypatch):
        """active provider 4096 占位（未知）→ 同族其他 provider 元数据窗口生效。"""
        from neurova.llm.llm_router import resolveModelContextWindowDetail
        from neurova.llm.model_facts import ModelRef, modelCapabilityFacts

        model = "deepseek/deepseek-v4.1-flash-1214-free"
        pm = _PM([
            _provider("toukenrouter", {
                model: {"context_window": 4096, "context_window_source": None,
                        "capabilities": ["text", "vision"]},
            }),
            _provider("kilo-code", {
                "deepseek/deepseek-v4.1-flash-1214": {
                    "context_window": 1048576, "capabilities": ["text"],
                },
            }),
        ])
        _patchManagers(monkeypatch, pm)

        window, source = resolveModelContextWindowDetail(model, "toukenrouter", manager=pm)
        assert window == 1048576, f"4096 占位应回退到同族窗口，实得 {window}（{source}）"
        assert source == "metadata"

        facts = modelCapabilityFacts(ModelRef("toukenrouter", model))
        assert facts.context_window == 1048576, (
            f"model_facts 必须与路由入口同值，实得 {facts.context_window} ({facts.evidence})"
        )

    def testProviderAwareExactBeatsOtherProvider(self, monkeypatch):
        """显式 provider_id：同模型名时 active provider 的精确元数据优先。"""
        from neurova.llm.llm_router import resolveModelContextWindowDetail
        from neurova.llm.model_facts import ModelRef, modelCapabilityFacts

        pm = _PM([
            _provider("active", {"shared-model": {"context_window": 64000}}),
            _provider("other", {"shared-model": {"context_window": 128000}}),
        ])
        _patchManagers(monkeypatch, pm)

        window, source = resolveModelContextWindowDetail("shared-model", "active", manager=pm)
        assert (window, source) == (64000, "metadata")
        facts = modelCapabilityFacts(ModelRef("active", "shared-model"))
        assert facts.context_window == 64000

    def testShorterQueryDoesNotMatchLongerVariant(self, monkeypatch):
        """短名查询不得反向命中更长的版本键（gpt-4 不能吃 gpt-4.1 的 1M 窗口）。"""
        from neurova.llm.llm_router import resolveModelContextWindowDetail

        pm = _PM([
            _provider("p1", {"openai/gpt-4.1": {"context_window": 1047576}}),
        ])
        _patchManagers(monkeypatch, pm)

        window, source = resolveModelContextWindowDetail("gpt-4", manager=pm)
        assert window == 8192, f"gpt-4 应回退到自身窗口 8192，实得 {window} ({source})"

    def testIncidentModelAdaptiveBudgetUsesResolvedWindow(self, monkeypatch, tmp_path):
        """incident 复现：active 4096 占位 + 同族 1M 元数据 → lite 预算自适应到 1M+bonus。"""
        from neurova.agent.loops.openai_loop import OpenAILoop
        from neurova.agent.turn_profile import clearTurnProfile, setTurnProfile
        from neurova.agent.gates import TokenBudgetGate

        monkeypatch.setenv("NEUROVA_AGENT_LIMITS_SETTINGS", str(tmp_path / "none.json"))
        monkeypatch.delenv("NEUROVA_EXEC_PROFILE", raising=False)
        monkeypatch.delenv("NEUROVA_AGENT_TOKEN_BUDGET", raising=False)
        model = "deepseek/deepseek-v4.1-flash-1214-free"
        pm = _PM([
            _provider("toukenrouter", {
                model: {"context_window": 4096, "context_window_source": None,
                        "capabilities": ["text", "vision"]},
            }),
            _provider("kilo-code", {
                "deepseek/deepseek-v4.1-flash-1214": {
                    "context_window": 1048576, "capabilities": ["text"],
                },
            }),
        ])
        _patchManagers(monkeypatch, pm)
        client = SimpleNamespace(
            model=model, provider_id="toukenrouter",
            config=SimpleNamespace(model=model),
        )
        agent = SimpleNamespace(
            llm_client=client,
            config=SimpleNamespace(name="incident-probe", agent_id="incident-probe-id"),
            _tool_messages_list=[], skill_registry=None, tool_router=None,
        )
        setTurnProfile("lite")
        try:
            loop = OpenAILoop(agent)
            gate = next(
                g for g in loop._buildGateRunner().gates if isinstance(g, TokenBudgetGate)
            )
        finally:
            clearTurnProfile()
        assert gate.max_tokens == 1048576 + 16000, (
            f"lite 档应按解析到的 1M 窗口 + vision 附加 = 1064576，实得 {gate.max_tokens}"
        )

    def testCompactionBudgetUsesProviderMetadata(self, monkeypatch):
        """主动压缩预算走统一窗口入口（provider 元数据可查到，不再是静态 None）。"""
        from neurova.agent.chat_compaction import ChatCompactionMixin

        model = "custom-meta-model"
        pm = _PM([_provider("p1", {model: {"context_window": 1048576}})])
        monkeypatch.setattr(
            "neurova.llm.provider_manager.get_provider_manager", lambda *a, **k: pm
        )
        mixin = ChatCompactionMixin.__new__(ChatCompactionMixin)
        mixin.config = SimpleNamespace(llm_config=SimpleNamespace(model=model))
        assert mixin._resolveContextBudget() == 1048576

    def testLlmClientInputBudgetUsesProviderMetadata(self, monkeypatch):
        """LLMClient 输入 token 闸门走统一窗口入口（不再只看静态目录表）。"""
        from neurova.llm.model_limits import resolve_config_output_budget
        from neurova.llm_client import LLMClient, LLMConfig

        model = "custom-meta-model"
        pm = _PM([_provider("p1", {model: {"context_window": 1048576}})])
        monkeypatch.setattr(
            "neurova.llm.provider_manager.get_provider_manager", lambda *a, **k: pm
        )
        client = LLMClient(LLMConfig(model=model, max_tokens=65536))
        expected_reserve = resolve_config_output_budget(client.config, client.provider_id)
        assert client._get_effective_input_budget() == 1048576 - expected_reserve

    def testContextPoolBudgetPassesProviderId(self, monkeypatch):
        """ContextPool 预算入口透传 provider_id，命中当前 provider 精确元数据。"""
        from neurova.context_pool import ContextPool

        pm = _PM([
            _provider("active", {"shared-model": {"context_window": 64000}}),
            _provider("other", {"shared-model": {"context_window": 128000}}),
        ])
        _patchManagers(monkeypatch, pm)
        assert ContextPool.get_token_budget_for_model(
            "shared-model", provider_id="active"
        ) == int(64000 * 0.6)

    def testImageTrimAndInjectorAndCompactionHardLimitShareResolver(self, monkeypatch):
        """图像分档 / 注入器窗口硬顶 / 自动压缩硬顶共用统一窗口解析（带 provider）。"""
        from neurova.context.image_trim_policy import (
            ULTRA_LONG_CONTEXT_IMAGE_KEEP_WINDOW,
            resolveImageKeepWindow,
        )
        from neurova.context.injector import UnifiedContextInjector
        from neurova.context.orchestrator_budget import ContextBudgetMixin
        from neurova.llm import model_limits

        model = "shared-window-model"
        pm = _PM([
            _provider("active", {model: {"context_window": 100000}}),
            _provider("other", {model: {"context_window": 1200000}}),
        ])
        _patchManagers(monkeypatch, pm)

        assert resolveImageKeepWindow(model, "active") == int(
            model_limits.MULTIMODAL_IMAGE_RETAIN_PER_TURN
        )
        assert resolveImageKeepWindow(model, "other") == ULTRA_LONG_CONTEXT_IMAGE_KEEP_WINDOW

        injector = UnifiedContextInjector(
            memory_manager=None, model_name=model, provider_id="active"
        )
        assert injector._windowCeiling() == int(100000 * 0.9)

        budgetMixin = ContextBudgetMixin.__new__(ContextBudgetMixin)
        budgetMixin.config = SimpleNamespace(llm_model=model, llm_provider="active")
        assert budgetMixin._resolve_auto_compact_hard_limit() == int(100000 * 0.9)
