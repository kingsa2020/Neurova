# -*- coding: utf-8 -*-
"""P1-5 回归：模型发现必须合并元数据，不得覆盖用户/探测显式配置。

根因：`discover_provider_models` 对每个模型以 `metadata[model.id] = entry`
整体替换，未保留既有 `model_metadata` 中的用户编辑与探测结果。发现链路
只应刷新上游发现字段，用户覆盖（user_config / user_override）与探测结论
必须保留。
"""
from __future__ import annotations

import pytest

from neurova.llm.provider_manager import LLMProviderManager, reset_provider_manager
from neurova.llm.providers.types import ModelInfo


@pytest.fixture
def mgr(tmp_path):
    reset_provider_manager()
    manager = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    provider = manager.add_provider(
        name="DiscoveryMetaProvider",
        provider="openai",
        base_url="https://discovery-meta.example/v1",
        api_key="sk-discovery-meta-123456",
        models=["gpt-4o"],
    )
    yield manager, provider
    reset_provider_manager()


def _fakeInstance(fetched):
    class _Inst:
        async def fetch_models(self):
            return list(fetched)

    return _Inst()


class TestDiscoveryPreservesMetadata:
    @pytest.mark.asyncio
    async def testDiscoveryPreservesUserOverriddenMetadata(self, mgr):
        manager, provider = mgr
        manager.update_model_metadata(
            provider.id,
            "gpt-4o",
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
        # B1-6 遗留上限字段：用户显式覆盖必须保留
        provider.model_metadata["gpt-4o"]["max_output_length"] = 7777
        provider.model_metadata["gpt-4o"]["max_output_length_source"] = "user_override"

        fetched = [
            ModelInfo(
                id="gpt-4o",
                name="Upstream GPT-4o",
                capabilities=["text"],
                max_tokens=2048,
                context_window=8192,
                metadata={"upstream_key": "fresh"},
            )
        ]
        manager._get_provider_instance = lambda pid: _fakeInstance(fetched)
        result = await manager.discover_provider_models(provider.id, merge=False)

        assert result["success"] is True
        meta = manager.get_provider(provider.id).model_metadata["gpt-4o"]
        assert meta["context_window"] == 500000
        assert meta["context_window_source"] == "user_config"
        assert meta["max_output_tokens"] == 128000
        assert meta["max_output_tokens_source"] == "user_config"
        assert meta["max_tokens"] == 128000
        assert meta["input_types"] == ["text", "image", "video", "pdf"]
        assert "vision" in meta["capabilities"] and "video" in meta["capabilities"]
        assert meta["structured_output"] is True
        assert meta["native_web_search"] is True
        assert meta["system_messages"] is False
        assert meta["reasoning_levels"] == ["low", "high", "max"]
        assert meta["reasoning_param_map"]["high"]["thinking"]["budget_tokens"] == 8192
        assert meta["smart_config"] is False
        assert meta["max_output_length"] == 7777
        assert meta["max_output_length_source"] == "user_override"
        # 发现字段仍应刷新
        assert meta["metadata"]["upstream_key"] == "fresh"

        view = manager._build_model_view(manager.get_provider(provider.id), "gpt-4o")
        assert view.context_window == 500000
        assert view.max_output_tokens == 128000
        assert view.structured_output is True

    @pytest.mark.asyncio
    async def testDiscoveryPreservesProbeAndCustomCapabilities(self, mgr):
        manager, provider = mgr
        assert manager.set_model_output_limit(
            provider.id, "gpt-4o", 65536, source="probed_accepted"
        )
        entry = provider.model_metadata["gpt-4o"]
        entry["capabilities"] = ["text", "vision", "reasoning"]
        entry["probe_source"] = "probed"
        entry["probed_at"] = "2026-12-29T10:00:00"

        fetched = [
            ModelInfo(
                id="gpt-4o",
                name="GPT-4o",
                capabilities=["text"],
                max_tokens=4096,
                context_window=4096,
            )
        ]
        manager._get_provider_instance = lambda pid: _fakeInstance(fetched)
        await manager.discover_provider_models(provider.id, merge=False)

        meta = manager.get_provider(provider.id).model_metadata["gpt-4o"]
        assert meta["max_output_tokens"] == 65536
        assert meta["max_output_tokens_source"] == "probed_accepted"
        assert meta["probe_source"] == "probed"
        assert meta["probed_at"] == "2026-12-29T10:00:00"
        assert "vision" in meta["capabilities"] and "reasoning" in meta["capabilities"]

    @pytest.mark.asyncio
    async def testDiscoveryPreservesRenamedModelName(self, mgr):
        manager, provider = mgr
        assert manager.rename_model_entry(provider.id, "gpt-4o", name="我的自定义模型")
        fetched = [ModelInfo(id="gpt-4o", name="Upstream Name", capabilities=["text"])]
        manager._get_provider_instance = lambda pid: _fakeInstance(fetched)
        await manager.discover_provider_models(provider.id, merge=False)

        meta = manager.get_provider(provider.id).model_metadata["gpt-4o"]
        assert meta["name"] == "我的自定义模型"
        assert meta.get("name_source") == "user_config"

    @pytest.mark.asyncio
    async def testDiscoveryRefreshesNonOverriddenFields(self, mgr):
        manager, provider = mgr
        provider.model_metadata["gpt-4o"] = {
            "id": "gpt-4o",
            "name": "Old Display Name",
            "capabilities": ["text"],
            "context_window": 4096,
            "context_window_source": "preset",
            "max_tokens": 4096,
            "metadata": {"stale": True},
        }
        fetched = [
            ModelInfo(
                id="gpt-4o",
                name="Fresh Display Name",
                capabilities=["text", "vision"],
                max_tokens=2048,
                context_window=88888,
                metadata={"fresh": True},
            )
        ]
        manager._get_provider_instance = lambda pid: _fakeInstance(fetched)
        await manager.discover_provider_models(provider.id, merge=False)

        meta = manager.get_provider(provider.id).model_metadata["gpt-4o"]
        assert meta["name"] == "Fresh Display Name"
        assert meta["context_window"] == 88888
        assert meta["max_tokens"] == 2048
        assert "vision" in meta["capabilities"]
        assert meta["metadata"] == {"fresh": True}
