# -*- coding: utf-8 -*-
"""未修复项清单 E 域（演进/协作/渠道/LLM/语音/Benchmark）收口守卫。

覆盖：
- E-06 分诊门适配器/沙箱复用、协议分派（原生 anthropic/gemini）、sandbox_enabled 消费；
- E-11/E-30 voice_pipeline 复用 app_state 管理器、装配失败不锁死且可重试；
- E-12 语音上下文调用方传 context_pool、单一写口 attachVoiceContext；
- E-13 QClaw 去假设端点、verify_signature 退役、工厂/入站 webhook/出站闭环接线；
- E-16/E-17 生产 suite 注册表含模型可见文本 eval case、CUA/观察台账接线；
- E-18 Neurflow 7 个内置模板启动种子接线；
- E-22 LLMClient 成本 provider 按 provider_id 解析、probe 走限流/预算/成本；
- E-23 旧 WeChatAdapter ilink 虚构端点退役；
- E-24 Session 入口统一 + intake 独立实例不改全局单例/环境；
- E-28/E-29 本地限流闸门不误当上游 429、非流式 max_switches 封顶。
"""
from __future__ import annotations

import ast
import asyncio
import pathlib
import time
from types import SimpleNamespace

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]


def _src(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


# ── E-06 分诊门 ─────────────────────────────────────────────────────


def test_triage_reuses_adapter_and_sandbox_quota_accumulates(monkeypatch):
    from neurova.llm.interfaces.provider_interface import Message, ProviderConfig
    from neurova.llm.sandbox.security_sandbox import SecuritySandbox
    from neurova.llm.triage import SmallBrainTriageGate

    config = ProviderConfig(api_key="k", model_name="gpt-4o-mini",
                            rate_limit_requests_per_minute=2)
    gate = SmallBrainTriageGate(provider_config=config)
    created = []

    class FakeAdapter:
        def __init__(self, cfg):
            self.config = cfg
            self.sandbox = SecuritySandbox(cfg)
            created.append(self)

        async def call(self, messages):
            ok, reason = self.sandbox.validate_request(messages, 1, [])
            if not ok:
                raise RuntimeError(reason)
            return SimpleNamespace(content='{"actionable": true, "reason": "ok"}')

    monkeypatch.setattr(
        "neurova.llm.triage.get_provider_registry",
        lambda: SimpleNamespace(create_instance=lambda provider_id, provider_type, config: FakeAdapter(config)),
    )

    async def _run():
        for _ in range(3):
            await gate._call_triage_model([Message(role="user", content="hi")])

    with pytest.raises(Exception, match="Rate limit exceeded"):
        asyncio.run(_run())
    assert len(created) == 1, "适配器/沙箱必须跨调用复用，配额才会累积"


def test_triage_protocol_follows_default_provider(monkeypatch):
    from neurova.llm.interfaces.provider_interface import ProviderConfig
    from neurova.llm.triage import SmallBrainTriageGate

    default_provider = SimpleNamespace(
        api_key="k", base_url="https://api.anthropic.com", default_model="claude-3-haiku",
        provider="anthropic",
    )
    monkeypatch.setattr(
        "neurova.llm.provider_manager.get_provider_manager",
        lambda: SimpleNamespace(get_default_provider=lambda: default_provider),
    )
    gate = SmallBrainTriageGate()
    cfg = gate._resolve_provider_config()
    assert cfg.provider_protocol == "anthropic"
    assert cfg.base_url == "https://api.anthropic.com"


def test_provider_config_sandbox_enabled_is_consumed():
    from neurova.llm.adapters.openai_adapter import OpenAIAdapter
    from neurova.llm.interfaces.provider_interface import ProviderConfig

    on = OpenAIAdapter(ProviderConfig(api_key="k", sandbox_enabled=True))
    off = OpenAIAdapter(ProviderConfig(api_key="k", sandbox_enabled=False))
    assert on._sandbox is not None
    assert off._sandbox is None


# ── E-11/E-30 voice_pipeline ────────────────────────────────────────


def test_voice_pipeline_reuses_app_state_managers(monkeypatch):
    from neurova import voice_pipeline as vp

    asr = object()
    tts = object()
    monkeypatch.setattr(vp, "_resolveAppStateManagers", lambda: (asr, tts, True))
    pipeline = vp.UnifiedVoicePipeline()
    pipeline._ensure_initialized()
    assert pipeline._asr_manager is asr
    assert pipeline._tts_manager is tts
    assert pipeline._initialized is True


def test_voice_pipeline_failure_does_not_lock_initialized(monkeypatch):
    import builtins

    from neurova import voice_pipeline as vp

    monkeypatch.setattr(vp, "_resolveAppStateManagers", lambda: (None, None, False))
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("neurova.asr") or name.startswith("neurova.tts"):
            raise ImportError("boom")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    pipeline = vp.UnifiedVoicePipeline()
    pipeline._init_retry_backoff = 0.0
    pipeline._ensure_initialized()
    assert pipeline._initialized is False, "装配失败不得锁死为已初始化"
    assert pipeline._init_retry_after > 0 or pipeline._init_retry_backoff == 0.0


# ── E-12 语音上下文 ─────────────────────────────────────────────────


def test_voice_callers_pass_context_pool():
    for rel in ("neurova/agent_core.py", "neurova/computer_use/voice_lane.py",
                "neurova/post_chat_response.py"):
        src = _src(rel)
        assert "context_pool" in src, f"{rel} 未传 context_pool"
    assert "attachVoiceContext(chat_metadata" in _src("neurova/agent_core.py")


# ── E-13 QClaw ──────────────────────────────────────────────────────


def test_qclaw_no_assumed_endpoint_and_closed_loop_wired():
    service_src = _src("neurova/channels/qclaw_service.py")
    qclaw_src = _src("neurova/channels/qclaw.py")
    assert "jprx.m.qq.com" not in service_src and "jprx.m.qq.com" not in qclaw_src
    assert "/api/v1/4310" not in service_src
    assert "verify_signature" not in service_src
    from neurova.channels.base import ChannelConfig
    from neurova.channels.qclaw import QClawAdapter
    from neurova.api.endpoints import channel_config

    adapter = channel_config._create_adapter(
        "qclaw", ChannelConfig(channel_type="qclaw", app_id="a", app_secret="s")
    )
    assert isinstance(adapter, QClawAdapter)
    assert adapter.inboundSupported is True
    assert callable(getattr(adapter, "verify_webhook_token", None))
    assert callable(getattr(adapter, "buildInboundMessage", None))
    channels_src = _src("neurova/api/endpoints/channels.py")
    assert "_handle_qclaw_webhook" in channels_src
    assert 'channel_type == "qclaw"' in channels_src


# ── E-16/E-17 Benchmark ─────────────────────────────────────────────


def test_all_eval_cases_registered_in_production_registry():
    from neurova.benchmark.suite_eval import (
        EVAL_CASE_SUITE_IDS,
        clearEvalCases,
        getSuiteTasks,
        listEvalCases,
        registerAllEvalCases,
    )

    clearEvalCases()
    total = registerAllEvalCases()
    assert total > 0
    suites = {case.suite_id for case in listEvalCases()}
    assert {"model-visible-text-v1", "triage-v1", "memory-compilation-v1"} <= suites
    for suite_id in EVAL_CASE_SUITE_IDS:
        assert getSuiteTasks(suite_id), f"{suite_id} 生产 suite 注册表为空"


def test_benchmark_endpoint_wires_cua_and_observation():
    src = _src("neurova/api/endpoints/benchmark.py")
    assert '"cua-v1"' in src and "runCuaTasks" in src
    from neurova.api.endpoints import benchmark as benchmark_api

    ids = {suite["id"] for suite in benchmark_api._SUITES}
    assert {"cua-v1", "model-visible-text-v1", "triage-v1"} <= ids
    cli = _src("scripts/benchmark_observation_ledger.py")
    assert "observationGateFromLedger" in cli and "runReplayObservationSpan" in cli


# ── E-18 Neurflow 模板 ──────────────────────────────────────────────


def test_builtin_templates_seeded_at_startup(tmp_path):
    from neurova.collaboration.neurflow.storage import NeurflowStorage
    from neurova.collaboration.neurflow.templates import seedBuiltinTemplates

    storage = NeurflowStorage(db_path=str(tmp_path / "nf.db"))
    first = seedBuiltinTemplates(storage)
    assert sum(1 for v in first.values() if v) == 7
    second = seedBuiltinTemplates(storage)
    assert sum(1 for v in second.values() if v) == 0
    assert len(storage.list_templates(requester_id="u1", is_admin=True)) >= 7
    assert "seedBuiltinTemplates" in _src("neurova/api/app_lifecycle.py")


# ── E-22 成本记账 ───────────────────────────────────────────────────


def test_llm_client_cost_provider_follows_provider_id(monkeypatch):
    from neurova.llm_client import LLMClient, LLMConfig

    recorded = []
    monkeypatch.setattr("neurova.llm_client.record_llm_cost",
                        lambda **kwargs: recorded.append(kwargs))
    monkeypatch.setattr("neurova.models.cost_tracking.record_llm_cost",
                        lambda **kwargs: recorded.append(kwargs))
    monkeypatch.setattr(LLMClient, "_createCompletion", lambda self, client, params: SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None, reasoning_content=None),
                                 finish_reason="stop")],
        usage=None, model="deepseek-chat", id="r1",
    ))
    client = LLMClient(LLMConfig(api_key="k", model="deepseek-chat"), provider_id="deepseek")
    client.client = object()
    client.chat([{"role": "user", "content": "hi"}])
    assert recorded and recorded[-1]["provider"] == "deepseek"


def test_probe_uses_limiter_budget_and_cost(monkeypatch):
    from neurova.llm.model_rate_limiter import ModelRateLimiter, reset_shared_limiter
    from neurova.llm.provider_manager import LLMProviderManager

    reset_shared_limiter()
    manager = LLMProviderManager.__new__(LLMProviderManager)
    provider = SimpleNamespace(id="p1", provider="openai", api_key="k",
                               base_url="https://api.openai.com/v1", enabled=True)
    manager._providers = {"p1": provider}
    manager._config_lock = __import__("threading").RLock()
    manager.get_provider = lambda pid: provider if pid == "p1" else None
    manager.get_model_output_limit = lambda pid, mid: 1024

    limiter = ModelRateLimiter(max_concurrent=1)
    limiter.acquire("m1", blocking=False)
    monkeypatch.setattr("neurova.llm.model_rate_limiter._shared_limiter", limiter)
    result = asyncio.run(manager.probe_model_output_limit("p1", "m1"))
    assert result["supported"] is False and result["source"] == "rate_limited"
    assert "限流" in result["detail"]
    reset_shared_limiter()


# ── E-23 旧 WeChat ilink ────────────────────────────────────────────


def test_legacy_wechat_ilink_fake_endpoint_retired():
    src = _src("neurova/channels/wechat.py")
    assert "ilink.wechat.bot" not in src
    from neurova.channels.wechat import WeChatAdapter

    adapter = WeChatAdapter()
    assert adapter.authenticate({"mode": "ilink", "bot_token": "t"}) is False
    assert asyncio.run(adapter.connect()) is False


# ── E-24 Session 入口 ───────────────────────────────────────────────


def test_intake_session_manager_is_independent_without_env_mutation(tmp_path, monkeypatch):
    import os

    from neurova.memory_ingest.intake import session_manager_for
    from neurova.session_manager import SessionManager, get_session_manager

    monkeypatch.delenv("NEUROVA_SESSIONS_DIR", raising=False)
    SessionManager._instance = None
    try:
        singleton = get_session_manager()
        independent = session_manager_for(str(tmp_path / "sessions"))
        assert independent is not singleton
        assert "NEUROVA_SESSIONS_DIR" not in os.environ
        assert get_session_manager() is singleton
    finally:
        SessionManager._instance = None


# ── E-28/E-29 LLM 限流/切换 ─────────────────────────────────────────


def test_local_rate_limit_gate_not_treated_as_upstream_429(monkeypatch):
    from neurova.llm.multi_model_client import MultiModelLLMClient
    from neurova.llm.model_rate_limiter import ModelRateLimiter, reset_shared_limiter

    reset_shared_limiter()
    limiter = ModelRateLimiter()
    limiter.report_429("model-a", pause_seconds=60)
    monkeypatch.setattr("neurova.llm.model_rate_limiter._shared_limiter", limiter)
    mmc = MultiModelLLMClient.__new__(MultiModelLLMClient)
    client = SimpleNamespace(
        client=SimpleNamespace(chat=lambda messages, **kw: (_ for _ in ()).throw(AssertionError("不应触达上游"))),
        model="model-a", provider=SimpleNamespace(id="p1"), increment_request=lambda success: None,
    )
    mmc._get_client_for_request = lambda model=None, provider_id=None: client
    mmc._sleeps = []

    async def fake_sleep(seconds):
        mmc._sleeps.append(seconds)

    mmc._sleep_for_retry = fake_sleep
    result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}]))
    assert result["success"] is False
    assert mmc._sleeps == [], "本地限流闸门拒绝不得按上游 429 等待 20s"
    assert limiter.pause_remaining("model-a") > 0, "本地闸门拒绝不得清掉全局 429 暂停"
    reset_shared_limiter()


def test_non_stream_chat_honors_max_switches(monkeypatch):
    from neurova.llm.multi_model_client import MultiModelLLMClient
    from neurova.llm_client import LLMConnectionError

    monkeypatch.setenv("NEUROVA_LLM_MAX_SWITCHES", "2")
    attempts = []

    def fail(messages, **kw):
        attempts.append(1)
        raise LLMConnectionError("connection reset")

    clients = [SimpleNamespace(client=SimpleNamespace(chat=fail), model=f"m{i}",
                               provider=SimpleNamespace(id=f"p{i}"),
                               increment_request=lambda success: None)
               for i in range(5)]
    mmc = MultiModelLLMClient.__new__(MultiModelLLMClient)
    mmc._clients = {f"p{i}/m{i}": c for i, c in enumerate(clients)}
    mmc._get_client_for_request = lambda model=None, provider_id=None: clients[0]
    chain = list(clients[1:])
    mmc._next_failover_client = lambda failed, excluded=None: chain.pop(0) if chain else None
    mmc._sleep_for_retry = lambda seconds: asyncio.sleep(0)

    async def no_retry(client, messages, **kwargs):
        return await client.client.chat(messages, **kwargs)

    monkeypatch.setattr(type(mmc), "_chat_with_retry", staticmethod(no_retry))
    result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}]))
    assert result["success"] is False
    assert len(attempts) == 2, f"max_switches=2 应最多试 2 个候选，实际 {len(attempts)}"
