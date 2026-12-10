# -*- coding: utf-8 -*-
"""N-06：凭据选择/轮换的异常分支必须留痕（语义裁定前先补证据）。

审计发现同一文件两条路径对「封禁库不可用」给出相反语义：
- `_select_credential_for` 回退首个启用凭据（fail-open，可用性优先）；
- `_rotate_credential_client` 放弃轮换返回 None（fail-closed）。

本用例只钉「异常必须记录、不得静默」——选择仍 fail-open、轮换仍
fail-closed，待产品裁定后再统一并另补测试。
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


def testSelectionFallbackLeavesWarning(tmp_path, monkeypatch, caplog):
    pm, provider = _poolProvider(tmp_path)
    _breakBlockStore(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="neurova.llm.multi_model_client"):
        mmc = MultiModelLLMClient(provider_manager=pm,
                                  scope=f"n06-select-{tmp_path.name}")
        cred = mmc._select_credential_for(provider, "stub-model")

    assert cred is not None and cred.credential_id == "key-1", \
        "本轮不改 fail-open 语义：封禁库故障仍回退首个启用凭据"
    assert "fail-open" in caplog.text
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
