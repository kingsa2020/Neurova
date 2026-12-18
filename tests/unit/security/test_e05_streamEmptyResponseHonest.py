# -*- coding: utf-8 -*-
"""LLM E-05：流式空响应耗尽候选时不得静默 return，须发 exhausted/error 事件并归档失败。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("openai")

from neurova.llm.multi_model_client import ModelClient, MultiModelLLMClient


class _EmptyStreamInner:
    async def chat_stream_async(self, messages, **kwargs):
        if False:
            yield None


def testEmptyStreamExhaustedEmitsEventsAndArchives(tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager

    pm = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    pm.add_provider(
        name="only", provider="openai", base_url="http://127.0.0.1:1/v1",
        api_key="sk-only", models=["stub-model"], default_model="stub-model", priority=20,
    )
    inner = _EmptyStreamInner()

    def fake_create(self, provider, model):
        mc = ModelClient(inner, provider, model)
        self._clients[f"{provider.id}/{model}"] = mc
        return mc

    async def scenario():
        with patch.object(MultiModelLLMClient, "_create_model_client", fake_create):
            mmc = MultiModelLLMClient(provider_manager=pm)
            archived = []
            mmc._archiveRequestAttempt = lambda **kwargs: archived.append(kwargs)
            items = [c async for c in mmc.chat_stream([{"role": "user", "content": "hi"}])]
            return mmc, items, archived

    mmc, items, archived = asyncio.run(scenario())
    dictItems = [c for c in items if isinstance(c, dict)]
    statuses = [c["retry_status"] for c in dictItems if "retry_status" in c]
    errors = [c for c in dictItems if "error" in c]

    assert any(s.get("phase") == "exhausted" and s.get("reason") == "empty_response"
               for s in statuses), f"空响应耗尽缺少 exhausted 事件: {dictItems}"
    assert errors, f"空响应耗尽缺少流内错误事件: {dictItems}"
    assert archived and archived[-1].get("errorKind") == "empty_response", (
        f"空响应未归档失败: {archived}")
    assert archived[-1].get("success") is False
    assert mmc._lastAttemptLedger.outcomes == ["empty"]
