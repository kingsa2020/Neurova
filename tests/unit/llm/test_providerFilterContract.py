# -*- coding: utf-8 -*-
"""P2-5：Provider 模型过滤契约（providers 无前缀回退 + output_modalities 独立输出能力）。

锁定：
1. providers 过滤：系列取自 model_id 前缀；无前缀 id 回退 model.provider 字段，
   带前缀与无前缀模型都按同一大小写不敏感语义命中。
2. output_modalities 与 input_modalities 独立映射输出侧能力：
   text→text、image→image_generation、audio→tts、video→video_generation；
   多个模态 OR 语义；仅输入视觉（vision）不等于可输出图片。
3. 模型带显式 metadata.architecture.output_modalities（OpenRouter 形态）时以显式
   输出模态为准。
4. OpenRouter 特化 filter_models 与通用过滤共用同一实现（R7 收口），不得漏修。
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from neurova.llm.provider_manager import LLMProviderManager, ProviderConfig
from neurova.llm.providers.openrouter_provider import OpenRouterProvider
from neurova.llm.providers.types import ModelInfo, ProviderCapability, ProviderType


def _mi(
    model_id: str,
    capabilities=(),
    provider: str = "",
    metadata=None,
    is_free: bool = False,
    pricing=None,
) -> ModelInfo:
    return ModelInfo(
        id=model_id,
        name=model_id,
        provider=provider,
        capabilities=list(capabilities),
        metadata=metadata or {},
        is_free=is_free,
        pricing=pricing or {},
    )


def _makeManager(provider_id: str = "opencode") -> LLMProviderManager:
    mgr = LLMProviderManager.__new__(LLMProviderManager)
    mgr._providers = {
        provider_id: ProviderConfig(
            id=provider_id,
            name="Provider",
            provider="openai",
            base_url="https://api.example.com/v1",
            models=[],
        )
    }
    mgr._default_provider_id = None
    mgr._config_lock = threading.RLock()
    mgr._save_config = MagicMock()
    mgr._config_path = MagicMock()
    mgr._provider_instances = {}
    return mgr


def _runGenericFilter(models, provider_id="opencode", **filters):
    """经 filter_provider_models 驱动无特化 filter_models 的通用过滤路径。"""
    mgr = _makeManager(provider_id)
    instance = MagicMock(spec=["fetch_models"])
    instance.fetch_models = AsyncMock(return_value=list(models))
    with patch.object(mgr, "_get_provider_instance", return_value=instance):
        return asyncio.run(mgr.filter_provider_models(provider_id, **filters))


class TestProvidersFilterNoPrefixFallback:
    def testNoPrefixModelMatchesProviderField(self):
        models = [
            _mi("gpt-4o", provider="openai"),
            _mi("claude-3", provider="anthropic"),
        ]
        result = _runGenericFilter(models, providers=["openai"])
        assert [m.id for m in result] == ["gpt-4o"]

    def testPrefixedAndNoPrefixModelsBothMatch(self):
        models = [
            _mi("gpt-4o", provider="openai"),
            _mi("openai/gpt-4o-mini", provider="openrouter"),
            _mi("anthropic/claude-3", provider="openrouter"),
        ]
        result = _runGenericFilter(models, providers=["OpenAI"])
        assert [m.id for m in result] == ["gpt-4o", "openai/gpt-4o-mini"]

    def testProviderFallbackDoesNotMatchUnrelatedSeries(self):
        models = [
            _mi("gpt-4o", provider="openrouter"),
            _mi("anthropic/claude-3", provider="openrouter"),
        ]
        result = _runGenericFilter(models, providers=["openai"])
        assert result == []


class TestOutputModalitiesIndependentMatching:
    @pytest.mark.parametrize(
        ("modality", "expected_id"),
        [
            ("text", "chat-text"),
            ("image", "image-gen"),
            ("audio", "tts-model"),
            ("video", "video-gen"),
        ],
    )
    def testOutputModalityMapsToOutputCapability(self, modality, expected_id):
        models = [
            _mi("chat-text", capabilities=[ProviderCapability.TEXT]),
            _mi("image-gen", capabilities=[ProviderCapability.IMAGE_GENERATION]),
            _mi("tts-model", capabilities=[ProviderCapability.TTS]),
            _mi("video-gen", capabilities=[ProviderCapability.VIDEO_GENERATION]),
            # 仅具备输入侧视觉理解能力的模型不能输出图片
            _mi("vision-input", capabilities=[ProviderCapability.VISION]),
            # 仅具备输入侧音频理解能力的模型不能输出音频
            _mi("audio-input", capabilities=[ProviderCapability.AUDIO]),
            # 仅具备输入侧视频理解能力的模型不能输出视频
            _mi("video-input", capabilities=[ProviderCapability.VIDEO]),
        ]
        result = _runGenericFilter(models, output_modalities=[modality])
        assert [m.id for m in result] == [expected_id]

    def testMultipleOutputModalitiesUseOrSemantics(self):
        models = [
            _mi("chat-text", capabilities=[ProviderCapability.TEXT]),
            _mi("image-gen", capabilities=[ProviderCapability.IMAGE_GENERATION]),
            _mi("video-gen", capabilities=[ProviderCapability.VIDEO_GENERATION]),
            _mi("vision-input", capabilities=[ProviderCapability.VISION]),
        ]
        result = _runGenericFilter(models, output_modalities=["image", "video"])
        assert [m.id for m in result] == ["image-gen", "video-gen"]

    def testExplicitArchitectureOutputModalitiesTakePrecedence(self):
        models = [
            _mi(
                "openai/gpt-image-1",
                capabilities=[ProviderCapability.TEXT, ProviderCapability.TOOL_USE],
                provider="openrouter",
                metadata={
                    "architecture": {
                        "input_modalities": ["text"],
                        "output_modalities": ["text", "image"],
                    }
                },
            ),
            _mi(
                "openai/gpt-4o",
                capabilities=[ProviderCapability.TEXT, ProviderCapability.TOOL_USE],
                provider="openrouter",
                metadata={
                    "architecture": {
                        "input_modalities": ["image", "text"],
                        "output_modalities": ["text"],
                    }
                },
            ),
        ]
        result = _runGenericFilter(models, output_modalities=["image"])
        assert [m.id for m in result] == ["openai/gpt-image-1"]

    def testOutputAndInputModalitiesCombineAsAnd(self):
        models = [
            _mi(
                "vision-image-gen",
                capabilities=[
                    ProviderCapability.VISION,
                    ProviderCapability.IMAGE_GENERATION,
                ],
            ),
            _mi("vision-chat", capabilities=[ProviderCapability.VISION, ProviderCapability.TEXT]),
            _mi("text-image-gen", capabilities=[ProviderCapability.IMAGE_GENERATION]),
        ]
        result = _runGenericFilter(
            models,
            input_modalities=["image"],
            output_modalities=["image"],
        )
        assert [m.id for m in result] == ["vision-image-gen"]


class TestOpenRouterFilterSharesContract:
    @pytest.fixture
    def provider(self) -> OpenRouterProvider:
        return OpenRouterProvider(
            provider_id="openrouter",
            api_key="not-a-real-credential",
            base_url="https://openrouter.ai/api/v1",
        )

    def testOpenRouterHonorsOutputModalities(self, provider):
        models = [
            _mi(
                "openai/gpt-image-1",
                capabilities=[ProviderCapability.TEXT],
                provider="openrouter",
                metadata={
                    "architecture": {
                        "input_modalities": ["text"],
                        "output_modalities": ["image"],
                    }
                },
            ),
            _mi(
                "deepseek/deepseek-chat",
                capabilities=[ProviderCapability.TEXT],
                provider="openrouter",
                metadata={
                    "architecture": {
                        "input_modalities": ["text"],
                        "output_modalities": ["text"],
                    }
                },
            ),
        ]
        result = provider.filter_models(models, output_modalities=["image"])
        assert [m.id for m in result] == ["openai/gpt-image-1"]

    def testOpenRouterNoPrefixFallbackMatchesProviderField(self, provider):
        models = [_mi("gpt-4o", provider="openai", capabilities=[ProviderCapability.TEXT])]
        result = provider.filter_models(models, providers=["openai"])
        assert [m.id for m in result] == ["gpt-4o"]
