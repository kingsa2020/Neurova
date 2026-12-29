# -*- coding: utf-8 -*-
"""P2-1：免 Key 服务商「配置/发现面放行、运行面拒建客户端」一致性。

锁定契约：
1. “服务商是否需要 API Key”只有一份判定（provider_manager 单源）：
   本地服务（ollama / lm_studio）与免 key 网关（opencode / kilo-code）无 key 放行；
   openrouter / openai 运行面仍需 key（仅模型发现可走公开端点）。
2. manager 的发现/连接预检、可联通标记、provider 端点的发现/筛选提示、
   multi_model_client 的默认初始化/懒建/refresh/failover/兼容候选全部同源。
3. 免 key 服务商无 key 时运行面必须真正建得出客户端：以占位 key 满足
   OpenAI SDK 非空凭证校验，同时不向网关发送 SDK 默认 Authorization 头。
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from neurova.llm.provider_manager import LLMProviderManager, ProviderConfig

KEYLESS_CASES = [
    ("opencode", "opencode"),
    ("kilo-code", "kilo"),
    ("lm_studio", "lm_studio"),
    ("lm-studio", "openai"),
    ("ollama", "ollama"),
]
KEY_REQUIRED_CASES = [
    ("openrouter", "openrouter"),
    ("openai", "openai"),
    ("deepseek", "openai"),
]


def _provider(provider_id: str, provider_type: str, api_key: str = "", models=None) -> ProviderConfig:
    return ProviderConfig(
        id=provider_id,
        name=provider_id,
        provider=provider_type,
        base_url="https://api.example.com/v1",
        api_key=api_key,
        models=list(models or []),
    )


def _bareManager() -> LLMProviderManager:
    with patch.object(LLMProviderManager, "__init__", lambda self, **kw: None):
        manager = LLMProviderManager.__new__(LLMProviderManager)
        manager._providers = {}
        manager._default_provider_id = None
        manager._config_lock = threading.RLock()
        manager._save_config = MagicMock()
        return manager


def _bareClient(provider: SimpleNamespace):
    from neurova.llm.multi_model_client import MultiModelLLMClient

    class _Manager:
        def __init__(self, providers):
            self._providers = {p.id: p for p in providers}

        def get_provider(self, provider_id):
            return self._providers.get(provider_id)

        def list_providers(self, enabled_only=False):
            providers = list(self._providers.values())
            if enabled_only:
                providers = [p for p in providers if getattr(p, "enabled", True)]
            return providers

        def get_default_provider(self):
            providers = list(self._providers.values())
            return providers[0] if providers else None

    client = MultiModelLLMClient.__new__(MultiModelLLMClient)
    client._provider_manager = _Manager([provider])
    client._clients = {}
    client._init_lock = threading.RLock()
    return client


def _nsProvider(provider_id: str, provider_type: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=provider_id,
        name=provider_id,
        provider=provider_type,
        base_url="http://127.0.0.1:9/v1",
        api_key="",
        encrypted_api_key=None,
        enabled=True,
        health_status="unknown",
        priority=10,
        models=["free-model"],
        default_model="free-model",
        compat_dict={},
        credentials=[],
        timeout=None,
        headers={},
        auth_method=None,
        config={},
    )


class TestSingleSourcePolicy:
    @pytest.mark.parametrize(("provider_id", "provider_type"), KEYLESS_CASES)
    def testKeylessProvidersDoNotRequireApiKey(self, provider_id, provider_type):
        from neurova.llm.provider_manager import providerRequiresApiKey

        assert providerRequiresApiKey(_provider(provider_id, provider_type)) is False

    @pytest.mark.parametrize(("provider_id", "provider_type"), KEY_REQUIRED_CASES)
    def testKeyedProvidersStillRequireApiKey(self, provider_id, provider_type):
        from neurova.llm.provider_manager import providerRequiresApiKey

        assert providerRequiresApiKey(_provider(provider_id, provider_type)) is True

    @pytest.mark.parametrize(("provider_id", "provider_type"), KEYLESS_CASES)
    def testManagerPrecheckAndConnectableAgreeWithSharedPolicy(self, provider_id, provider_type):
        provider = _provider(provider_id, provider_type)
        manager = _bareManager()
        assert manager._requires_api_key_missing(provider) is False
        assert manager._is_provider_connectable(provider) is True

    def testKeyedProviderWithoutKeyIsNotConnectable(self):
        provider = _provider("openrouter", "openrouter")
        manager = _bareManager()
        assert manager._is_provider_connectable(provider) is False


class TestProviderEndpointKeylessHints:
    @pytest.mark.parametrize(("provider_id", "provider_type"), KEYLESS_CASES)
    def testDiscoverDoesNotInjectMissingKeyHint(self, provider_id, provider_type):
        from neurova.api.endpoints import provider as provider_module

        fake_manager = MagicMock()
        fake_manager.get_provider = MagicMock(
            return_value=_provider(provider_id, provider_type),
        )
        fake_manager.discover_provider_models = AsyncMock(return_value={
            "success": True, "models": [], "discovered_count": 0,
            "last_synced_at": None, "used_static_fallback": False,
            "error_kind": None, "message": "",
        })
        with patch.object(provider_module, "_get_provider_manager", return_value=fake_manager):
            request = MagicMock()
            request.state.request_id = "p21-discover"
            result = asyncio.run(
                provider_module.discover_models(
                    request, provider_id, {"role": "user", "user_id": "7"},
                ),
            )
        assert not result["data"].get("message")

    @pytest.mark.parametrize(("provider_id", "provider_type"), KEYLESS_CASES)
    def testFilterDoesNotEarlyReturnMissingKeyHint(self, provider_id, provider_type):
        from neurova.api.endpoints import provider as provider_module

        fake_manager = MagicMock()
        fake_manager.get_provider = MagicMock(
            return_value=_provider(provider_id, provider_type),
        )
        fake_manager.filter_provider_models = AsyncMock(return_value=[])
        with patch.object(provider_module, "_get_provider_manager", return_value=fake_manager):
            request = MagicMock()
            request.state.request_id = "p21-filter"
            body = MagicMock()
            body.providers = None
            body.input_modalities = None
            body.output_modalities = None
            body.max_prompt_price = None
            body.is_free = True
            result = asyncio.run(
                provider_module.filter_provider_models(
                    request, provider_id, body, {"role": "user", "user_id": "7"},
                ),
            )
        assert not result["data"].get("message")
        fake_manager.filter_provider_models.assert_awaited_once()


class TestMultiModelRuntimeKeyless:
    @pytest.mark.parametrize(("provider_id", "provider_type"), KEYLESS_CASES)
    def testCanBuildClientAndLazyInitAllowKeyless(self, provider_id, provider_type):
        from neurova.llm.provider_manager import providerCanBuildClient

        provider = _nsProvider(provider_id, provider_type)
        assert providerCanBuildClient(provider) is True

        client = _bareClient(provider)
        created = []
        client._create_model_client = lambda p, m: created.append((p.id, m)) or "client-obj"
        assert client._try_lazy_init(provider_id, "free-model") == "client-obj"
        assert created == [(provider_id, "free-model")]

    @pytest.mark.parametrize(("provider_id", "provider_type"), KEYLESS_CASES)
    def testFindKvableRefreshAndCompatCandidatesAllowKeyless(self, provider_id, provider_type):
        provider = _nsProvider(provider_id, provider_type)
        client = _bareClient(provider)
        assert client._find_kvable_provider() is provider

        rebuilt = []
        client._dropProviderClients = lambda pid: 0
        client._initialize_provider_clients = lambda p: rebuilt.append(p.id)
        assert client.refresh_provider(provider_id) is True
        assert rebuilt == [provider_id]

        rows = client.requestCompatCandidates(provider_id=provider_id)
        assert rows != [], "免 key 服务商被兼容候选筛选排除"

    def testFindKvableSkipsKeylessProviderWithoutModels(self):
        """免 key 内置模板无模型时不得抢占默认兜底，应落到有模型的可建服务商。"""
        emptyKeyless = _nsProvider("kilo-code", "kilo")
        emptyKeyless.models = []
        emptyKeyless.default_model = None
        keyed = _nsProvider("runtime-gateway", "openai")
        keyed.api_key = "sk-runtime"
        client = _bareClient(emptyKeyless)
        client._provider_manager._providers[keyed.id] = keyed
        client._provider_manager._providers = {
            emptyKeyless.id: emptyKeyless,
            keyed.id: keyed,
        }

        assert client._find_kvable_provider() is keyed

    @pytest.mark.parametrize(("provider_id", "provider_type"), [("opencode", "opencode"), ("lm_studio", "lm_studio")])
    def testCreateModelClientBuildsKeylessProviderWithoutKey(self, provider_id, provider_type):
        pytest.importorskip("openai")
        from neurova.llm.multi_model_client import MultiModelLLMClient

        provider = _provider(
            provider_id,
            provider_type,
            api_key="",
            models=["free-model"],
        )
        client = MultiModelLLMClient.__new__(MultiModelLLMClient)
        client._provider_manager = SimpleNamespace(
            get_provider=lambda pid: provider if pid == provider.id else None,
        )
        client._clients = {}
        client._init_lock = threading.RLock()

        model_client = client._create_model_client(provider, "free-model")
        assert model_client is not None
        assert getattr(model_client.client, "client", None) is not None
        assert model_client.client.config.omit_authorization is True

    def testCreateModelClientStillGatesKeyedProviderWithoutKey(self):
        from neurova.llm.multi_model_client import MultiModelLLMClient

        provider = _provider(
            "openrouter",
            "openrouter",
            api_key="",
            models=["openai/gpt-4o"],
        )
        client = MultiModelLLMClient.__new__(MultiModelLLMClient)
        client._provider_manager = SimpleNamespace(
            get_provider=lambda pid: provider if pid == provider.id else None,
        )
        client._clients = {}
        client._init_lock = threading.RLock()

        assert client._create_model_client(provider, "openai/gpt-4o") is None


class TestKeylessRuntimeAuthorizationHeader:
    def testKeylessRuntimeClientOmitsSdkBearerHeader(self, monkeypatch):
        import httpx2

        import neurova.llm_client as llmMod

        seen = {}

        def handler(request):
            seen.update({k.lower(): v for k, v in request.headers.items()})
            body = json.dumps({
                "id": "chatcmpl-p21",
                "object": "chat.completion",
                "created": 1,
                "model": "free-model",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "pong"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }).encode("utf-8")
            return httpx2.Response(
                200, headers={"content-type": "application/json"}, content=body,
            )

        realClient = httpx2.Client
        realAsyncClient = httpx2.AsyncClient

        class FakeClient(realClient):
            def __init__(self, *args, **kwargs):
                kwargs["transport"] = httpx2.MockTransport(handler)
                super().__init__(*args, **kwargs)

        class FakeAsyncClient(realAsyncClient):
            def __init__(self, *args, **kwargs):
                kwargs["transport"] = httpx2.MockTransport(handler)
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(httpx2, "Client", FakeClient)
        monkeypatch.setattr(httpx2, "AsyncClient", FakeAsyncClient)

        cfg = llmMod.LLMConfig(
            api_key="",
            base_url="https://runtime.example/v1",
            model="free-model",
            omit_authorization=True,
        )
        client = llmMod.LLMClient(cfg)
        client.client.chat.completions.create(
            model="free-model",
            messages=[{"role": "user", "content": "hi"}],
        )

        assert "authorization" not in seen
