# -*- coding: utf-8 -*-
"""P1-3 运行面：Provider 高级配置必须真正影响出站请求。

覆盖：
- ProviderConfig 持久化字段 → MultiModelLLMClient 建出的 LLMConfig（headers /
  auth_method / generation_params / 已知采样默认值）；
- LLMClient 出站头：auth_method="api_key" 发 x-api-key 且不再发 SDK 默认
  Authorization: Bearer；自定义 headers 附加；bearer 模式自定义头进 default_headers；
- 生成参数：temperature/max_tokens/top_p 覆盖默认值，未知键（seed/stop）展开进请求体；
- 服务商发现/探测实例（_get_provider_instance）与原生协议客户端（Anthropic /
  Gemini / Ollama）同样消费 provider 级 headers 与 auth_method。
"""
from __future__ import annotations

import json

import httpx2
import pytest

import neurova.llm_client as llmMod
from neurova.llm.provider_manager import LLMProviderManager


def _manager(tmp_path) -> LLMProviderManager:
    return LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})


def _addAdvancedGateway(manager: LLMProviderManager):
    added = manager.add_provider(
        name="Runtime Gateway",
        provider="openai",
        base_url="https://runtime.example/v1",
        api_key="sk-runtime",
        models=["m1"],
        default_model="m1",
    )
    assert manager.update_provider(
        added.id,
        auth_method="api_key",
        headers={"X-App": "cli"},
        config={"temperature": 0.25, "top_p": 0.9, "max_tokens": 300, "seed": 42, "stop": ["END"]},
    )
    return added


@pytest.fixture(autouse=True)
def _cleanScopeInstances():
    from neurova.llm.multi_model_client import MultiModelLLMClient

    before = set(MultiModelLLMClient._instances)
    yield
    for scope in set(MultiModelLLMClient._instances) - before:
        MultiModelLLMClient._instances.pop(scope, None)


class TestRuntimePropagation:
    def testMultiModelClientConfigCarriesAdvancedProviderConfig(self, tmp_path):
        from neurova.llm.multi_model_client import MultiModelLLMClient

        manager = _manager(tmp_path)
        added = _addAdvancedGateway(manager)
        mmc = MultiModelLLMClient(provider_manager=manager, scope="p13-advanced")

        modelClient = mmc.get_client(added.id, "m1")
        assert modelClient is not None
        cfg = modelClient.client.config
        assert cfg.headers == {"X-App": "cli"}
        assert cfg.auth_method == "api_key"
        assert cfg.generation_params == {
            "temperature": 0.25,
            "top_p": 0.9,
            "max_tokens": 300,
            "seed": 42,
            "stop": ["END"],
        }
        assert cfg.temperature == pytest.approx(0.25)
        assert cfg.top_p == pytest.approx(0.9)
        assert cfg.max_tokens == 300

    def testGenerationParamsReachRequestParams(self, tmp_path):
        from neurova.llm.multi_model_client import MultiModelLLMClient

        manager = _manager(tmp_path)
        added = _addAdvancedGateway(manager)
        mmc = MultiModelLLMClient(provider_manager=manager, scope="p13-request")
        rawClient = mmc.get_client(added.id, "m1").client

        params = rawClient._build_request_params(
            [{"role": "user", "content": "hi"}], stream=False
        )
        assert params["temperature"] == pytest.approx(0.25)
        assert params["top_p"] == pytest.approx(0.9)
        assert params["max_tokens"] == 300
        assert params["seed"] == 42
        assert params["stop"] == ["END"]
        # 显式 kwargs 仍然优先于 provider 级默认生成参数
        params2 = rawClient._build_request_params(
            [{"role": "user", "content": "hi"}], stream=False, temperature=0.9, max_tokens=512
        )
        assert params2["temperature"] == pytest.approx(0.9)
        assert params2["max_tokens"] == 512

    def testDiscoveryProviderInstanceHeadersUseAdvancedConfig(self, tmp_path):
        manager = _manager(tmp_path)
        added = _addAdvancedGateway(manager)

        instance = manager._get_provider_instance(added.id)
        headers = instance._make_headers()
        assert headers["x-api-key"] == "sk-runtime"
        assert "Authorization" not in headers
        assert headers["X-App"] == "cli"


class TestOpenAICompatibleClientHeaders:
    def testApiKeyAuthStripsBearerAndSendsXApiKey(self, monkeypatch):
        seen = {}

        def handler(request):
            seen.update({k.lower(): v for k, v in request.headers.items()})
            body = json.dumps(
                {
                    "id": "chatcmpl-x",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "m1",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "pong"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            ).encode("utf-8")
            return httpx2.Response(
                200, headers={"content-type": "application/json"}, content=body
            )

        realClient = httpx2.Client
        realAsyncClient = httpx2.AsyncClient

        # 用子类注入 MockTransport（OpenAI SDK 会用 isinstance(x, httpx2.Client) 校验）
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
            api_key="sk-runtime",
            base_url="https://runtime.example/v1",
            model="m1",
            headers={"X-App": "cli"},
            auth_method="api_key",
        )
        client = llmMod.LLMClient(cfg)
        client.client.chat.completions.create(model="m1", messages=[{"role": "user", "content": "hi"}])

        assert seen.get("x-api-key") == "sk-runtime"
        assert seen.get("x-app") == "cli"
        assert "authorization" not in seen, "api_key 认证模式不得再带 SDK 默认 Bearer"

    def testBearerModePassesCustomHeadersToSdk(self, monkeypatch):
        captured = {}

        def fakeFactory(**kwargs):
            captured.update(kwargs)

            class _Dummy:
                def close(self):
                    pass

            return _Dummy()

        monkeypatch.setattr(llmMod, "OpenAI", fakeFactory)
        monkeypatch.setattr(llmMod, "AsyncOpenAI", fakeFactory)
        monkeypatch.setattr(llmMod, "OPENAI_AVAILABLE", True)
        monkeypatch.setattr(llmMod, "ASYNC_OPENAI_AVAILABLE", True)

        cfg = llmMod.LLMConfig(
            api_key="sk-runtime",
            base_url="https://runtime.example/v1",
            model="m1",
            headers={"X-App": "cli"},
            auth_method="bearer",
        )
        llmMod.LLMClient(cfg)

        assert captured.get("default_headers") == {"X-App": "cli"}
        assert captured.get("http_client") is None


class TestNativeClientHeaders:
    def testAnthropicNativeClientUsesProviderHeadersAndAuthMethod(self):
        from neurova.llm.providers.anthropic_client import AnthropicNativeClient

        cfg = llmMod.LLMConfig(
            api_key="sk-native",
            base_url="https://native.example",
            model="claude-x",
            headers={"X-App": "cli"},
            auth_method="bearer",
        )
        headers = AnthropicNativeClient(cfg)._headers()
        assert headers["Authorization"] == "Bearer sk-native"
        assert "x-api-key" not in headers
        assert headers["X-App"] == "cli"

    def testGeminiNativeClientUsesCustomHeadersByDefaultApiKey(self):
        from neurova.llm.providers.gemini_client import GeminiNativeClient

        cfg = llmMod.LLMConfig(
            api_key="sk-gemini",
            base_url="https://gemini.example",
            model="gemini-x",
            headers={"X-App": "cli"},
        )
        headers = GeminiNativeClient(cfg)._headers()
        assert headers["x-goog-api-key"] == "sk-gemini"
        assert headers["X-App"] == "cli"

    def testOllamaNativeClientUsesCustomHeaders(self):
        from neurova.llm.providers.ollama_native import OllamaNativeClient

        cfg = llmMod.LLMConfig(
            api_key="sk-ollama",
            base_url="http://localhost:11434/v1",
            model="llama-x",
            headers={"X-App": "cli"},
            auth_method="api_key",
        )
        headers = OllamaNativeClient(cfg)._headers()
        assert headers["x-api-key"] == "sk-ollama"
        assert headers["X-App"] == "cli"
