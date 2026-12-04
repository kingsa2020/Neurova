# -*- coding: utf-8 -*-
"""Provider 方法单一事实源守卫（审计 2026-12-03 §5.5 / 批次 4c）。

AST 对比结论（2026-12-04 现场）：
- `fetch_models` 六份子类实现与 BaseProvider 逐字相同 → 可直接退役；
- `create_chat_model` lm_studio/openai/openrouter 三份同体（ChatOpenAI 装配）
  → 抽 BaseProvider._createOpenAICompatibleChatModel；
- `check_model_connection` gemini/lm_studio/ollama/openrouter 四份同体
  → 抽 BaseProvider._checkModelConnectionByCreate；
- `_make_headers` 实为四种语义（无鉴权/仅 Bearer/Anthropic/OpenRouter），
  不是复制，保留。
本守卫钉住：上述退役不得复活为第二份实现。
"""

from neurova.llm.providers import (
    GeminiProvider,
    LMStudioProvider,
    OllamaProvider,
    OpenAIProvider,
    OpenRouterProvider,
    AnthropicProvider,
)


def testFetchModelsOnlyDefinedInBase():
    for cls in (
        AnthropicProvider,
        GeminiProvider,
        LMStudioProvider,
        OllamaProvider,
        OpenAIProvider,
        OpenRouterProvider,
    ):
        assert "fetch_models" not in cls.__dict__, (
            f"{cls.__name__} 又自带一份 fetch_models —— 与 BaseProvider 同体复制"
        )


def testCreateChatModelDelegatesToBaseHelper():
    for cls in (LMStudioProvider, OpenAIProvider, OpenRouterProvider):
        method = cls.__dict__["create_chat_model"]
        assert method.__code__.co_names and "_createOpenAICompatibleChatModel" in method.__code__.co_names, (
            f"{cls.__name__}.create_chat_model 未委托 BaseProvider._createOpenAICompatibleChatModel"
        )


def testCheckModelConnectionDelegatesToBaseHelper():
    for cls in (GeminiProvider, LMStudioProvider, OllamaProvider, OpenRouterProvider):
        method = cls.__dict__["check_model_connection"]
        assert "_checkModelConnectionByCreate" in method.__code__.co_names, (
            f"{cls.__name__}.check_model_connection 未委托 BaseProvider._checkModelConnectionByCreate"
        )
