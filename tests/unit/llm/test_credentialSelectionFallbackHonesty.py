# -*- coding: utf-8 -*-
"""N-06：凭据选择/轮换在封禁库不可用时统一 fail-closed，且异常必须留痕。

2026-12-10 裁定（用户拍板）：封禁优先——选择路径与轮换路径在封禁库故障时
都拒绝建客户端/轮换并返回 None，不再静默回退首个启用凭据。
"""

from __future__ import annotations

import logging

from neurova.llm.multi_model_client import ModelClient, MultiModelLLMClient


def _poolProvider(tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager

    pm = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    p = pm.add_provider(name="pool-svc", provider="openai",
                        base_url="https://example.invalid/v1", api_key="sk-one",
                        models=["stub-model"], default_model="stub-model")
    pm.add_credential(p.id, api_key="sk-two", label="备用号")
    return pm, pm.get_provider(p.id)


def _breakBlockStore(monkeypatch):
    from neurova.llm.credentials import blocks as blocks_mod

    def boom():
        raise RuntimeError("block store unavailable")

    monkeypatch.setattr(blocks_mod, "get_shared_block_store", boom)


def testSelectionFailureIsFailClosedWithWarning(tmp_path, monkeypatch, caplog):
    pm, provider = _poolProvider(tmp_path)
    _breakBlockStore(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        mmc = MultiModelLLMClient(provider_manager=pm,
                                  scope=f"n06-select-{tmp_path.name}")
        cred = mmc._select_credential_for(provider, "stub-model")

    assert cred is None, "封禁库故障时选择路径必须 fail-closed，不得回退未校验凭据"
    assert "fail-closed" in caplog.text
    assert "block store unavailable" in caplog.text, "异常原文必须进日志"


def testRotationFailureLeavesWarning(tmp_path, monkeypatch, caplog):
    pm, provider = _poolProvider(tmp_path)
    _breakBlockStore(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        mmc = MultiModelLLMClient(provider_manager=pm,
                                  scope=f"n06-rotate-{tmp_path.name}")
        failed = ModelClient(client=None, provider=provider,
                             model="stub-model", credential_id="key-1")
        rotated = mmc._rotate_credential_client(failed)

    assert rotated is None, "本轮不改 fail-closed 语义：封禁库故障时不轮换"
    assert "fail-closed" in caplog.text
    assert "block store unavailable" in caplog.text, "异常原文必须进日志"


def testFailClosedHitsAreCountedInMetrics(tmp_path, monkeypatch):
    """N-06 后续：fail-closed 不能只是日志——/metrics 上要有可告警读数。"""
    from neurova.core.metrics import get_metrics

    pm, provider = _poolProvider(tmp_path)
    _breakBlockStore(monkeypatch)
    counter = get_metrics().credential_selection_failures_total

    def _value(phase: str) -> float:
        return counter.labels(provider=provider.id, phase=phase,
                              error_class="RuntimeError")._value.get()

    # 构造本身会初始化默认客户端并触发一次选择失败；基线在构造之后取。
    mmc = MultiModelLLMClient(provider_manager=pm,
                              scope=f"n06-metric-{tmp_path.name}")
    before_select, before_rotate = _value("select"), _value("rotate")
    mmc._select_credential_for(provider, "stub-model")
    failed = ModelClient(client=None, provider=provider,
                         model="stub-model", credential_id="key-1")
    mmc._rotate_credential_client(failed)

    assert _value("select") == before_select + 1
    assert _value("rotate") == before_rotate + 1
