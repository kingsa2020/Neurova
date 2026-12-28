# -*- coding: utf-8 -*-
"""多模型客户端记账失败可见性（审计第 2 条）：成功后入账/持久化不得静默吞没。

缺陷实形：`multi_model_client._chat_single_attempt` 把归一化、内存记账、
SQLite 历史落盘、原生成本与校准采样全部包在一个 `try/except Exception: pass`
里；流式路径同一块只在 debug 级别留一句，同文件健康度/指标/配对计数等多处
`except Exception: pass`。任一辅助记账失败既无告警，又会把后续阶段一起拖死。

契约：
1. 辅助记账失败不得把已成功的模型回复改判为请求失败；
2. 每个失败阶段必须留下 WARNING 级、含阶段名称的可见日志（带异常上下文）；
3. 阶段之间相互隔离：前一阶段失败，后续阶段仍须执行（例如内存记账失败
   仍落 SQLite、历史落盘失败仍记原生成本/校准）；
4. 归一化失败退回估值口径并继续入账。
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

from neurova.llm.multi_model_client import ModelClient, MultiModelLLMClient
from neurova.llm_client import LLMResponse


class _UsageInner:
    def count_tokens(self, text):
        return 4

    def count_message_tokens(self, messages, tools=None):
        return 9

    def chat(self, messages, **kwargs):
        return LLMResponse(
            content="ok",
            model="stub-model",
            usage={"prompt_tokens": 11, "completion_tokens": 7},
            finish_reason="stop",
        )


def _providerManager(tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager

    pm = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    p = pm.add_provider(
        name="usage-fail-svc",
        provider="openai",
        base_url="https://example.invalid/v1",
        api_key="sk-one",
        models=["stub-model"],
        default_model="stub-model",
    )
    return pm, p.id


def _buildClient(tmp_path, inner, monkeypatch=None):
    from unittest.mock import patch

    pm, pid = _providerManager(tmp_path)

    def fakeCreate(self, provider, model, credential_id=""):
        mc = ModelClient(inner, provider, model, credential_id=credential_id or "key-1")
        self._clients[f"{provider.id}/{model}#{mc.credential_id}"] = mc
        return mc

    with patch.object(MultiModelLLMClient, "_create_model_client", fakeCreate):
        mmc = MultiModelLLMClient(provider_manager=pm, scope=f"usage-{tmp_path.name}")
    # 原生成本与 providers 映射无关，统一捕获以断言阶段执行
    costs = []

    def _captureCost(client, usage):
        costs.append(dict(usage))

    monkeypatch.setattr(MultiModelLLMClient, "_recordNativeCost", staticmethod(_captureCost))
    return mmc, pid, costs


def _warnings(caplog, keyword):
    return [
        r for r in caplog.records
        if r.levelno >= logging.WARNING and keyword in r.getMessage()
    ]


def testMemoryAccountingFailureStillPersistsAndWarns(tmp_path, monkeypatch, caplog):
    mmc, pid, costs = _buildClient(tmp_path, _UsageInner(), monkeypatch)
    history = []

    class _BrokenAccounting:
        def record(self, **kw):
            raise RuntimeError("ledger boom")

    class _History:
        def record(self, **kw):
            history.append(kw)
            return None

    import neurova.core.usage_accounting as ua_mod
    import neurova.core.usage_history as uh_mod

    monkeypatch.setattr(ua_mod, "get_usage_accounting", lambda: _BrokenAccounting())
    monkeypatch.setattr(uh_mod, "get_usage_history", lambda: _History())

    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}], model="stub-model", provider_id=pid))

    assert result.get("success") is True, result
    assert _warnings(caplog, "内存记账失败"), "内存记账失败被静默吞没，无 WARNING"
    assert history and history[-1]["prompt_tokens"] == 11, "内存记账失败拖死了后续历史落盘"
    assert costs, "内存记账失败拖死了后续原生成本记账"


def testHistoryFailureStillRecordsCostAndWarns(tmp_path, monkeypatch, caplog):
    mmc, pid, costs = _buildClient(tmp_path, _UsageInner(), monkeypatch)
    records = []

    class _Accounting:
        def record(self, **kw):
            records.append(kw)
            return kw

    class _BrokenHistory:
        def record(self, **kw):
            raise RuntimeError("sqlite boom")

    import neurova.core.usage_accounting as ua_mod
    import neurova.core.usage_history as uh_mod

    monkeypatch.setattr(ua_mod, "get_usage_accounting", lambda: _Accounting())
    monkeypatch.setattr(ua_mod, "set_task_last_call", lambda *a, **k: None)
    monkeypatch.setattr(uh_mod, "get_usage_history", lambda: _BrokenHistory())

    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}], model="stub-model", provider_id=pid))

    assert result.get("success") is True, result
    assert records, "历史落盘失败不得影响内存记账"
    assert _warnings(caplog, "历史落盘失败"), "历史落盘失败被静默吞没，无 WARNING"
    assert costs, "历史落盘失败拖死了后续原生成本记账"


def testNormalizationFailureFallsBackToEstimateAndWarns(tmp_path, monkeypatch, caplog):
    mmc, pid, costs = _buildClient(tmp_path, _UsageInner(), monkeypatch)
    records = []

    class _Accounting:
        def record(self, **kw):
            records.append(kw)
            return kw

    class _History:
        def record(self, **kw):
            return None

    import neurova.core.usage_accounting as ua_mod
    import neurova.core.usage_history as uh_mod
    from neurova.llm.model_runtime.entities import LLMResult

    def _boom(cls, response):
        raise ValueError("normalize boom")

    monkeypatch.setattr(ua_mod, "get_usage_accounting", lambda: _Accounting())
    monkeypatch.setattr(ua_mod, "set_task_last_call", lambda *a, **k: None)
    monkeypatch.setattr(uh_mod, "get_usage_history", lambda: _History())
    monkeypatch.setattr(LLMResult, "from_llm_response", classmethod(_boom))

    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}], model="stub-model", provider_id=pid))

    assert result.get("success") is True, result
    assert _warnings(caplog, "归一化失败"), "usage 归一化失败被静默吞没，无 WARNING"
    assert records, "归一化失败后未继续入账（应退回估值口径）"
    assert records[-1]["estimated"] is True, f"归一化失败应以估值口径入账：{records[-1]}"
    assert records[-1]["prompt_tokens"] == 9 and records[-1]["completion_tokens"] == 4, records[-1]


def testCalibrationFailureVisibleAndIsolated(tmp_path, monkeypatch, caplog):
    mmc, pid, costs = _buildClient(tmp_path, _UsageInner(), monkeypatch)
    records = []
    history = []

    class _Accounting:
        def record(self, **kw):
            records.append(kw)
            return kw

    class _History:
        def record(self, **kw):
            history.append(kw)
            return None

    import neurova.core.usage_accounting as ua_mod
    import neurova.core.usage_history as uh_mod
    import neurova.core.token_calibration as tc

    monkeypatch.setattr(ua_mod, "get_usage_accounting", lambda: _Accounting())
    monkeypatch.setattr(ua_mod, "set_task_last_call", lambda *a, **k: None)
    monkeypatch.setattr(uh_mod, "get_usage_history", lambda: _History())
    monkeypatch.setattr(tc, "wantsSample", lambda model: True)
    monkeypatch.setattr(tc, "recordOutputSample", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("calib boom")))

    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}], model="stub-model", provider_id=pid))

    assert result.get("success") is True, result
    assert records and history and costs, "校准采样失败不得影响前面已完成阶段"
    assert _warnings(caplog, "校准采样失败"), "校准采样失败被静默吞没，无 WARNING"


class _StreamInner:
    async def chat_stream_async(self, messages, **kwargs):
        yield SimpleNamespace(
            content="你", reasoning_content=None, usage=None, tool_calls=None, finish_reason=None
        )
        yield SimpleNamespace(
            content="好",
            reasoning_content=None,
            usage={"prompt_tokens": 3, "completion_tokens": 5},
            tool_calls=None,
            finish_reason="stop",
        )


async def _collect(gen):
    return [c async for c in gen]


def testStreamMemoryAccountingFailureVisibleAndIsolated(tmp_path, monkeypatch, caplog):
    mmc, pid, costs = _buildClient(tmp_path, _StreamInner(), monkeypatch)
    history = []

    class _BrokenAccounting:
        def record(self, **kw):
            raise RuntimeError("stream ledger boom")

    class _History:
        def record(self, **kw):
            history.append(kw)
            return None

    import neurova.core.usage_accounting as ua_mod
    import neurova.core.usage_history as uh_mod
    import neurova.core.token_calibration as tc

    monkeypatch.setattr(ua_mod, "get_usage_accounting", lambda: _BrokenAccounting())
    monkeypatch.setattr(uh_mod, "get_usage_history", lambda: _History())
    monkeypatch.setattr(tc, "wantsSample", lambda model: False)

    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        items = asyncio.run(_collect(mmc.chat_stream([{"role": "user", "content": "hi"}], model="stub-model", provider_id=pid)))

    assert any(getattr(c, "content", None) == "你" for c in items if not isinstance(c, dict))
    assert _warnings(caplog, "内存记账失败"), "流式内存记账失败仅 debug/静默，无 WARNING"
    assert history and history[-1]["completion_tokens"] == 5, "流式内存记账失败拖死了历史落盘"


def testStreamHistoryFailureVisible(tmp_path, monkeypatch, caplog):
    mmc, pid, costs = _buildClient(tmp_path, _StreamInner(), monkeypatch)
    records = []

    class _Accounting:
        def record(self, **kw):
            records.append(kw)
            return kw

    class _BrokenHistory:
        def record(self, **kw):
            raise RuntimeError("stream sqlite boom")

    import neurova.core.usage_accounting as ua_mod
    import neurova.core.usage_history as uh_mod
    import neurova.core.token_calibration as tc

    monkeypatch.setattr(ua_mod, "get_usage_accounting", lambda: _Accounting())
    monkeypatch.setattr(ua_mod, "set_task_last_call", lambda *a, **k: None)
    monkeypatch.setattr(uh_mod, "get_usage_history", lambda: _BrokenHistory())
    monkeypatch.setattr(tc, "wantsSample", lambda model: False)

    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        asyncio.run(_collect(mmc.chat_stream([{"role": "user", "content": "hi"}], model="stub-model", provider_id=pid)))

    assert records, "流式历史落盘失败不得影响内存记账"
    assert _warnings(caplog, "历史落盘失败"), "流式历史落盘失败仅 debug/静默，无 WARNING"


def testProviderHealthAndMetricsFailuresWarn(tmp_path, monkeypatch, caplog):
    mmc, pid, costs = _buildClient(tmp_path, _UsageInner(), monkeypatch)
    records = []

    class _Accounting:
        def record(self, **kw):
            records.append(kw)
            return kw

    class _History:
        def record(self, **kw):
            return None

    import neurova.core.usage_accounting as ua_mod
    import neurova.core.usage_history as uh_mod
    import neurova.core.metrics as metrics_mod
    import neurova.llm.provider_manager as pm_mod

    monkeypatch.setattr(ua_mod, "get_usage_accounting", lambda: _Accounting())
    monkeypatch.setattr(ua_mod, "set_task_last_call", lambda *a, **k: None)
    monkeypatch.setattr(uh_mod, "get_usage_history", lambda: _History())
    monkeypatch.setattr(
        pm_mod,
        "get_provider_manager",
        lambda: SimpleNamespace(
            mark_provider_success=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("health boom")),
            mark_provider_failure=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("health boom")),
        ),
    )
    monkeypatch.setattr(
        metrics_mod,
        "get_metrics",
        lambda: SimpleNamespace(
            record_llm_call=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("metrics boom")),
            record_circuit_rejection=lambda *a, **k: None,
        ),
    )
    # 让 _mark_provider_health 原始实现在测试中生效（_buildClient 未动它）
    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}], model="stub-model", provider_id=pid))

    assert result.get("success") is True, result
    assert _warnings(caplog, "健康度"), "provider 健康度上报失败被静默吞没，无 WARNING"
    assert _warnings(caplog, "metrics"), "llm metrics 上报失败被静默吞没，无 WARNING"
    assert records, "辅助观测失败不得影响 usage 记账"