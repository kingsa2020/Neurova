# -*- coding: utf-8 -*-
"""N-05：model_runtime 接入生产适配器——chat 记账走 LLMResult/LLMUsage 归一。

审计 12-08 判定该包生产零导入。2026-12-10 裁定「接入真实适配器」：把
`multi_model_client` 的 usage 记账从手写 `_uval` 切到
`LLMResult.from_llm_response`（entities 对 LLMResponse 的适配器），并让
`LLMUsage.from_provider_dict` 同时接受 SDK usage 对象与 dict。

本用例钉行为差：兼容网关常回 `{"prompt": 11, "completion": 7}` 别名键，
旧 `_uval` 只认 `prompt_tokens/completion_tokens` → 记 0；适配器归一后记真值。
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from neurova.llm.multi_model_client import ModelClient, MultiModelLLMClient
from neurova.llm_client import LLMResponse


class _Inner:
    def chat(self, messages, **kwargs):
        return LLMResponse(content="ok", model="stub-model",
                           usage={"prompt": 11, "completion": 7},
                           finish_reason="stop")


def _providerManager(tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager

    pm = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    p = pm.add_provider(name="rt-svc", provider="openai",
                        base_url="https://example.invalid/v1", api_key="sk-one",
                        models=["stub-model"], default_model="stub-model")
    return pm, p.id


def testChatUsageFlowsThroughModelRuntimeAdapter(tmp_path, monkeypatch):
    records = []

    class _Accounting:
        def record(self, **kw):
            records.append(kw)
            return kw

    import neurova.core.usage_accounting as ua_mod

    monkeypatch.setattr(ua_mod, "get_usage_accounting", lambda: _Accounting())
    monkeypatch.setattr(ua_mod, "set_task_last_call", lambda *a, **k: None)

    class _History:
        def record(self, **kw):
            return None

    import neurova.core.usage_history as uh_mod

    monkeypatch.setattr(uh_mod, "get_usage_history", lambda: _History())

    pm, pid = _providerManager(tmp_path)
    inner = _Inner()

    def fakeCreate(self, provider, model, credential_id=""):
        mc = ModelClient(inner, provider, model,
                         credential_id=credential_id or "key-1")
        self._clients[f"{provider.id}/{model}#{mc.credential_id}"] = mc
        return mc

    with patch.object(MultiModelLLMClient, "_create_model_client", fakeCreate):
        mmc = MultiModelLLMClient(provider_manager=pm, scope=f"n05-{tmp_path.name}")
        result = asyncio.run(mmc.chat(
            [{"role": "user", "content": "hi"}],
            model="stub-model", provider_id=pid))

    assert result.get("success") is True, result
    assert records, "usage 记账未触发"
    assert records[-1]["prompt_tokens"] == 11, "别名键 prompt 未被归一"
    assert records[-1]["completion_tokens"] == 7, "别名键 completion 未被归一"
