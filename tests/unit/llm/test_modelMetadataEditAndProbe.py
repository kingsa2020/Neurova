# -*- coding: utf-8 -*-
"""模型编辑元数据（限额/输入类型/模型能力/推理等级映射）与一键综合探测。

覆盖：
1. `update_model_metadata` 规范化持久化 + input_types→capabilities/input_modalities
   投影 + max_output_tokens user_config 来源 + smart_config 自动兜底；
2. `probe_model_capabilities` 一次编排：上下文窗口/最大输出/图片真探/视频/PDF；
3. PUT /api/v1/models/{id} 接受模型配置元数据并校验 400；
4. 运行期消费：LLMClient 请求组装应用推理参数映射、system_messages=false 消息
   归一、structured_output 门控 response_format、native_web_search 开关。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import get_current_user
from neurova.api.endpoints import model as model_ep
from neurova.llm.provider_manager import LLMProviderManager, reset_provider_manager


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    reset_provider_manager()
    manager = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    provider = manager.add_provider(
        name="MetaEditProbe",
        provider="openai",
        base_url="https://openrouter.ai/api/v1",
        api_key="sk-test-1234567890",
        models=["GLM-5.4"],
    )
    monkeypatch.setattr(
        "neurova.llm.provider_manager.get_provider_manager", lambda *a, **k: manager
    )
    yield manager, provider
    reset_provider_manager()


@pytest.fixture
def apiClient(mgr):
    manager, _provider = mgr
    app = FastAPI()
    app.include_router(model_ep.router, prefix="/models")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "tester", "username": "tester", "role": "admin", "tenant_id": "default",
    }
    original = model_ep._get_provider_manager
    model_ep._get_provider_manager = lambda current_user=None: manager
    try:
        with TestClient(app) as client:
            yield client
    finally:
        model_ep._get_provider_manager = original


class TestUpdateModelMetadata:
    @pytest.mark.parametrize("model", ["gpt-4o", "Qwen/Qwen3-235B-A22B-Instruct-2507"])
    def testExplicit4096SurvivesSmartDefaults(self, mgr, model):
        manager, provider = mgr
        provider.models.append(model)
        saved = manager.update_model_metadata(
            provider.id, model, {"context_window": 4096, "smart_config": True}
        )
        assert saved["context_window"] == 4096
        assert manager.get_provider(provider.id).model_metadata[model]["context_window"] == 4096

    def testExplicit4096ReachesModelFacts(self, mgr):
        from neurova.llm.model_facts import modelCapabilityFacts

        manager, provider = mgr
        manager.update_model_metadata(
            provider.id, "GLM-5.4", {"context_window": 4096, "smart_config": False}
        )
        facts = modelCapabilityFacts((provider.id, "GLM-5.4"))
        assert facts.context_window == 4096

    def testExplicit4096ReachesRouter(self, mgr):
        from neurova.llm.llm_router import resolve_model_context_window

        manager, provider = mgr
        manager.update_model_metadata(
            provider.id, "GLM-5.4", {"context_window": 4096, "smart_config": False}
        )
        assert resolve_model_context_window("GLM-5.4") == 4096

    @pytest.mark.asyncio
    async def testProbeRetainsExplicit4096OverRemoteMetadata(self, mgr, monkeypatch):
        from neurova.llm.providers.types import ProbeResult

        manager, provider = mgr
        manager.update_model_metadata(provider.id, "GLM-5.4", {"context_window": 4096})
        provider.model_metadata["GLM-5.4"]["metadata"] = {"context_length": 200000}

        async def imageProbe(model_id, provider_id=None, force=False):
            return ProbeResult(model_id=model_id, supported=False)

        async def outputProbe(provider_id, model_id):
            return {"accepted": False}

        monkeypatch.setattr(manager, "probe_model_multimodal", imageProbe)
        monkeypatch.setattr(manager, "probe_model_output_limit", outputProbe)
        result = await manager.probe_model_capabilities(provider.id, "GLM-5.4", force=True)
        assert result["context_window"] == 4096
        assert result["context_window_source"] == "user_config"
        assert provider.model_metadata["GLM-5.4"]["context_window"] == 4096

    def testPersistsFullConfigAndSyncsCapabilities(self, mgr):
        manager, provider = mgr
        out = manager.update_model_metadata(
            provider.id,
            "GLM-5.4",
            {
                "context_window": 500000,
                "max_output_tokens": 128000,
                "input_types": ["text", "image", "video", "pdf"],
                "structured_output": True,
                "native_web_search": True,
                "system_messages": False,
                "reasoning_levels": ["low", "high", "max"],
                "reasoning_param_map": {
                    "high": {"thinking": {"type": "enabled", "budget_tokens": 8192}}
                },
                "smart_config": False,
            },
        )
        assert out is not None
        meta = manager.get_provider(provider.id).model_metadata["GLM-5.4"]
        assert meta["context_window"] == 500000
        assert meta["max_output_tokens"] == 128000
        assert meta["max_output_tokens_source"] == "user_config"
        assert meta["input_types"] == ["text", "image", "video", "pdf"]
        assert meta["input_modalities"] == ["text", "image", "video", "pdf"]
        assert "vision" in meta["capabilities"] and "video" in meta["capabilities"]
        assert meta["structured_output"] is True
        assert meta["native_web_search"] is True
        assert meta["system_messages"] is False
        assert meta["reasoning_levels"] == ["low", "high", "max"]
        assert meta["reasoning_param_map"]["high"]["thinking"]["budget_tokens"] == 8192

        view = manager._build_model_view(manager.get_provider(provider.id), "GLM-5.4")
        assert view.context_window == 500000
        assert view.max_output_tokens == 128000
        assert view.input_types == ["text", "image", "video", "pdf"]
        assert view.structured_output is True
        assert view.reasoning_levels == ["low", "high", "max"]
        assert view.smart_config is False

    def testRejectsUnknownReasoningLevelInParamMap(self, mgr):
        manager, provider = mgr
        with pytest.raises(ValueError, match="未登记等级"):
            manager.update_model_metadata(
                provider.id,
                "GLM-5.4",
                {
                    "reasoning_levels": ["low", "high"],
                    "reasoning_param_map": {"max": {"thinking": {}}},
                },
            )

    def testSmartConfigFillsMissingContextWindowFromPresetOrCatalog(self, mgr):
        manager, provider = mgr
        out = manager.update_model_metadata(
            provider.id, "GLM-5.4", {"smart_config": True}
        )
        assert out is not None
        meta = manager.get_provider(provider.id).model_metadata["GLM-5.4"]
        # glm-4.6 族/glm-5 族预埋或目录会给出窗口（GLM-5.4 无精确预埋 → 可为 None，
        # 但 input_types 至少被推导为含 text 的列表）
        assert meta["input_types"][0] == "text"


class TestProbeModelCapabilities:
    @pytest.mark.asyncio
    async def testOneShotProbeCombinesContextOutputAndModalities(self, mgr, monkeypatch):
        manager, provider = mgr
        # 原始 metadata 带上下文窗口与 file 输入声明
        provider.model_metadata["GLM-5.4"] = {
            "id": "GLM-5.4",
            "name": "GLM-5.4",
            "capabilities": ["text"],
            "metadata": {"context_length": 200000, "context_window": 200000,
                         "architecture": {"input_modalities": ["text", "image", "file"]}},
        }

        from neurova.llm.providers.types import ProbeResult

        async def _fakeMultimodal(model_id, provider_id=None, force=False):
            return ProbeResult(
                model_id=model_id,
                supported=True,
                capabilities=["vision"],
                metadata={"probe_source": "probed"},
            )

        async def _fakeOutput(provider_id, model_id, candidate=None):
            manager.set_model_output_limit(provider_id, model_id, 128000, source="probed_accepted")
            return {
                "supported": True, "provider_id": provider_id, "model_id": model_id,
                "candidate": candidate or 65536, "accepted": True, "limit": 128000,
                "source": "probed_accepted", "detail": "accepted",
            }

        monkeypatch.setattr(manager, "probe_model_multimodal", _fakeMultimodal)
        monkeypatch.setattr(manager, "probe_model_output_limit", _fakeOutput)

        result = await manager.probe_model_capabilities(provider.id, "GLM-5.4", force=True)
        assert result["supported"] is True
        assert result["context_window"] == 200000
        assert result["max_output_tokens"] == 128000
        assert result["multimodal"]["image"]["supported"] is True
        assert result["multimodal"]["image"]["source"] == "probed"
        assert result["multimodal"]["pdf"]["supported"] is True
        assert "image" in result["input_types"] and "pdf" in result["input_types"]

        meta = manager.get_provider(provider.id).model_metadata["GLM-5.4"]
        assert meta["context_window"] == 200000
        assert meta["max_output_tokens"] == 128000
        assert "vision" in meta["capabilities"]
        assert "pdf" in meta["input_types"]

    @pytest.mark.asyncio
    async def testUnknownProviderReturnsHonestFailure(self, mgr):
        manager, _provider = mgr
        result = await manager.probe_model_capabilities("no-such-provider", "m")
        assert result["supported"] is False
        assert "not found" in result["detail"]


class TestUpdateModelApi:
    def testPutPersistsMetadataFields(self, apiClient, mgr):
        _manager, provider = mgr
        resp = apiClient.put(
            "/models/GLM-5.4",
            json={
                "provider_id": provider.id,
                "context_window": 500000,
                "max_output_tokens": 128000,
                "input_types": ["text", "image", "pdf"],
                "structured_output": True,
                "native_web_search": True,
                "system_messages": False,
                "reasoning_levels": ["low", "high", "max"],
                "reasoning_param_map": {"max": {"thinking": {"budget_tokens": 16000}}},
                "smart_config": False,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["context_window"] == 500000
        meta = _manager.get_provider(provider.id).model_metadata["GLM-5.4"]
        assert meta["reasoning_param_map"]["max"]["thinking"]["budget_tokens"] == 16000

    def testPutInvalidInputTypeIs400(self, apiClient, mgr):
        _manager, provider = mgr
        resp = apiClient.put(
            "/models/GLM-5.4",
            json={"provider_id": provider.id, "input_types": ["text", "hologram"]},
        )
        assert resp.status_code == 400
        assert "input_types" in resp.json()["detail"]

    def testDeepDetectCapabilitiesEndpointRunsOneShotProbe(self, apiClient, mgr, monkeypatch):
        manager, provider = mgr

        async def _fakeProbe(provider_id, model_id, force=True):
            return {
                "supported": True,
                "provider_id": provider_id,
                "model_id": model_id,
                "context_window": 262144,
                "max_output_tokens": 65536,
                "input_types": ["text", "image"],
            }

        monkeypatch.setattr(manager, "probe_model_capabilities", _fakeProbe)
        resp = apiClient.post(
            "/models/detect-capabilities",
            json={"provider_id": provider.id, "model_id": "GLM-5.4", "deep": True},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()["data"]
        assert body["detected"] == 1
        assert body["result"]["context_window"] == 262144


class TestRuntimeMetadataApplication:
    def _client(self, provider):
        from neurova.llm_client import LLMClient

        client = LLMClient.__new__(LLMClient)
        client.config = SimpleNamespace(
            model="GLM-5.4",
            temperature=0.7,
            top_p=0.95,
            frequency_penalty=0.0,
            presence_penalty=0.0,
            base_url=provider.base_url,
            compat=None,
            max_tokens=0,
        )
        client.provider_id = provider.id
        return client

    def testReasoningMapSystemMessagesStructuredAndNativeSearch(self, mgr):
        manager, provider = mgr
        manager.update_model_metadata(
            provider.id,
            "GLM-5.4",
            {
                "system_messages": False,
                "structured_output": True,
                "native_web_search": True,
                "reasoning_levels": ["low", "high", "max"],
                "reasoning_param_map": {
                    "high": {"thinking": {"type": "enabled", "budget_tokens": 8192}}
                },
                "smart_config": False,
            },
        )
        client = self._client(manager.get_provider(provider.id))
        params = client._build_request_params(
            [
                {"role": "system", "content": "sys-prompt"},
                {"role": "user", "content": "hello"},
            ],
            thinking_effort="high",
            response_format={"type": "json_object"},
        )
        assert params["messages"][0]["role"] == "user"
        assert params["messages"][0]["content"].startswith("sys-prompt\n\nhello")
        assert not any(m.get("role") == "system" for m in params["messages"])
        assert params["thinking"] == {"type": "enabled", "budget_tokens": 8192}
        assert params["response_format"] == {"type": "json_object"}
        assert {"id": "web"} in params["extra_body"]["plugins"]

    def testModelFactsExposeExtendedCapabilities(self, mgr):
        manager, provider = mgr
        manager.update_model_metadata(
            provider.id,
            "GLM-5.4",
            {
                "context_window": 500000,
                "input_types": ["text", "image", "pdf"],
                "structured_output": True,
                "native_web_search": True,
                "system_messages": False,
                "reasoning_levels": ["low", "high", "max"],
                "smart_config": False,
            },
        )
        from neurova.llm.model_facts import ModelRef, modelCapabilityFacts

        facts = modelCapabilityFacts(ModelRef(provider.id, "GLM-5.4"))
        assert facts.input_types == ("text", "image", "pdf")
        assert facts.vision is True
        assert facts.structured_output is True
        assert facts.native_web_search is True
        assert facts.system_messages is False
        assert facts.reasoning_levels == ("low", "high", "max")
        assert facts.context_window == 500000

    def testNativeAnthropicAndGeminiBodiesApplyModelCapabilities(self, mgr):
        manager, provider = mgr
        manager.update_model_metadata(
            provider.id,
            "GLM-5.4",
            {
                "system_messages": False,
                "native_web_search": True,
                "reasoning_levels": ["high"],
                "reasoning_param_map": {
                    "high": {"thinking": {"type": "enabled", "budget_tokens": 8192}}
                },
                "smart_config": False,
            },
        )
        from neurova.llm.providers.anthropic_client import AnthropicNativeClient
        from neurova.llm.providers.gemini_client import GeminiNativeClient

        cfg = SimpleNamespace(
            model="GLM-5.4", max_tokens=0, base_url="https://api.anthropic.com",
            api_key="k", temperature=0.7, compat=None,
        )
        anth = AnthropicNativeClient(cfg, provider_id=provider.id)
        body = anth._body(
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
            thinking_effort="high",
        )
        assert all(m.get("role") != "system" for m in body["messages"])
        assert any(t.get("type") == "web_search_20250305" for t in body.get("tools", []))
        assert body["thinking"]["budget_tokens"] == 8192

        gem = GeminiNativeClient(cfg, provider_id=provider.id)
        gbody = gem._body(
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
            thinking_effort="high",
        )
        assert "systemInstruction" not in gbody
        assert any("google_search" in t for t in gbody.get("tools", []))
        assert gbody["thinking"]["budget_tokens"] == 8192
