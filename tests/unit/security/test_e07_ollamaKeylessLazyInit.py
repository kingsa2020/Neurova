# -*- coding: utf-8 -*-
"""LLM E-07：无 api_key 的 ollama 服务商可懒加载/refresh/failover/兼容声明选择。"""
from __future__ import annotations

from types import SimpleNamespace
import threading

from neurova.llm.multi_model_client import MultiModelLLMClient


class _Manager:
    def __init__(self, providers):
        self.providers = providers

    def get_provider(self, provider_id):
        return next((p for p in self.providers if p.id == provider_id), None)

    def list_providers(self, enabled_only=False):
        return list(self.providers)


def _ollama():
    return SimpleNamespace(
        id="ollama-local", name="Ollama", provider="ollama",
        base_url="http://127.0.0.1:11434/v1", api_key="", encrypted_api_key=None,
        enabled=True, models=["qwen2.5"], default_model="qwen2.5",
        compat_dict={}, credentials=[],
    )


def _client(provider):
    c = MultiModelLLMClient.__new__(MultiModelLLMClient)
    c._provider_manager = _Manager([provider])
    c._clients = {}
    c._init_lock = threading.RLock()
    return c


def testTryLazyInitAllowsKeylessOllama():
    provider = _ollama()
    c = _client(provider)
    created = []
    c._create_model_client = lambda p, m: created.append((p.id, m)) or "client-obj"

    assert c._try_lazy_init("ollama-local", "qwen2.5") == "client-obj"
    assert created == [("ollama-local", "qwen2.5")]


def testFindKvableProviderIncludesKeylessOllama():
    provider = _ollama()
    c = _client(provider)

    assert c._find_kvable_provider() is provider


def testRefreshProviderRebuildsKeylessOllama():
    provider = _ollama()
    c = _client(provider)
    rebuilt = []
    c._dropProviderClients = lambda pid: 0
    c._initialize_provider_clients = lambda p: rebuilt.append(p.id)

    assert c.refresh_provider("ollama-local") is True
    assert rebuilt == ["ollama-local"]


def testRequestCompatCandidatesIncludesKeylessOllama():
    provider = _ollama()
    c = _client(provider)

    rows = c.requestCompatCandidates(provider_id="ollama-local")
    assert rows != [], "keyless ollama 被兼容候选筛选排除"
