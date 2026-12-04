# -*- coding: utf-8 -*-
"""LM Studio Provider 接线（审计 2026-12-03 P2-06）。

专用类 LMStudioProvider 已实现并有单测，但 provider_manager 的 type_map
没有 "lm_studio"，未知类型一律回落 OpenAIProvider——专用模型发现、
连接诊断与 vision 探测因此在生产从未执行。本用例钉住：配置
provider="lm_studio" 时，实例化结果必须是 LMStudioProvider 本身。
"""

from neurova.llm.provider_manager import LLMProviderManager
from neurova.llm.providers.lm_studio_provider import LMStudioProvider


def testLMStudioConfigInstantiatesDedicatedProvider(tmp_path):
    manager = LLMProviderManager({"config_path": str(tmp_path / "providers.json")})
    config = manager.add_provider(
        name="LM Studio",
        provider="lm_studio",
        base_url="http://localhost:1234/v1",
    )
    instance = manager._get_provider_instance(config.id)
    assert instance is not None, "LM Studio 实例不应为空"
    assert isinstance(instance, LMStudioProvider), (
        f"lm_studio 回落到了 {type(instance).__name__}——type_map 未接线"
    )
    assert instance.provider_id == config.id
