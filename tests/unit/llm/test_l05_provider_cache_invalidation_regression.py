"""M-?/L-05 回归测试：update_provider 改 api_key/base_url 后必须失效实例缓存。

红绿：无修复时 _provider_instances 把实例永久缓存，update_provider 改 key 后
不失效 → 第二次 _get_provider_instance 仍返回旧实例（api_key=="a"，即"填了 key 还是 401"）
→ 断言 inst2.api_key == "b" 失败（红）；修复后（update_provider 内 pop 缓存）→ 绿。
"""

from types import SimpleNamespace
from unittest.mock import patch

import neurova.llm.provider_manager as pm_mod
from neurova.llm.provider_manager import LLMProviderManager, ProviderConfig


class FakeProvider:
    def __init__(self, provider_id=None, provider_type=None, api_key="", base_url=""):
        self.api_key = api_key
        self.base_url = base_url


def test_l05_cache_invalidated_on_update():
    fake_cfg = SimpleNamespace(
        id="p1",
        provider="openai",
        api_key="a",
        base_url="",
        models=None,
        model_metadata=None,
        name="p1",
    )

    with patch.object(LLMProviderManager, "_load_config", lambda self: None), \
         patch.object(LLMProviderManager, "_save_config", lambda self: None):
        mgr = LLMProviderManager(config={})
        mgr._providers = {"p1": fake_cfg}

        target = "neurova.llm.providers"
        with patch(f"{target}.OpenAIProvider", FakeProvider), \
             patch(f"{target}.AnthropicProvider", FakeProvider), \
             patch(f"{target}.GeminiProvider", FakeProvider), \
             patch(f"{target}.OllamaProvider", FakeProvider), \
             patch(f"{target}.OpenCodeProvider", FakeProvider), \
             patch(f"{target}.OpenRouterProvider", FakeProvider):

            inst1 = mgr._get_provider_instance("p1")
            assert inst1.api_key == "a"

            mgr.update_provider("p1", api_key="b")

            inst2 = mgr._get_provider_instance("p1")
            assert inst2.api_key == "b", "L-05: update_provider 后旧实例缓存必须失效"


def _patchedProviderClasses():
    target = "neurova.llm.providers"
    return (
        patch(f"{target}.OpenAIProvider", FakeProvider),
        patch(f"{target}.AnthropicProvider", FakeProvider),
        patch(f"{target}.GeminiProvider", FakeProvider),
        patch(f"{target}.OllamaProvider", FakeProvider),
        patch(f"{target}.OpenCodeProvider", FakeProvider),
        patch(f"{target}.OpenRouterProvider", FakeProvider),
    )


def test_l05_credentialPoolCacheInvalidatedOnUpdate():
    """凭据池缓存键是 provider_id:credential_id；update_provider 改 key 必须一并失效。

    红：只 pop(provider_id) 会留下 p1:key-1 的旧实例，改 key 后仍拿旧 key → 401。
    """
    provider = ProviderConfig(
        id="p1",
        name="p1",
        provider="openai",
        base_url="https://old.example.com/v1",
        api_key="old-key",
    )

    with patch.object(LLMProviderManager, "_load_config", lambda self: None), \
         patch.object(LLMProviderManager, "_save_config", lambda self: None):
        mgr = LLMProviderManager(config={})
        mgr._providers = {"p1": provider}

        patches = _patchedProviderClasses()
        for p in patches:
            p.start()
        try:
            inst1 = mgr._get_provider_instance("p1")
            assert inst1.api_key == "old-key"
            assert "p1:key-1" in mgr._provider_instances

            mgr.update_provider("p1", api_key="new-key", base_url="https://new.example.com/v1")

            inst2 = mgr._get_provider_instance("p1")
            assert inst2 is not inst1, "凭据池缓存实例必须失效并重建"
            assert inst2.api_key == "new-key", "改 key 后不得复用旧凭据实例"
            assert inst2.base_url == "https://new.example.com/v1"
        finally:
            for p in patches:
                p.stop()


def test_l05_removeProviderEvictsCredentialPoolInstances():
    """remove_provider 同属实例缓存生命周期，删除后旧实例不得被同 id 新配置复用。"""
    provider = ProviderConfig(
        id="p1",
        name="p1",
        provider="openai",
        base_url="https://old.example.com/v1",
        api_key="old-key",
    )
    replacement = ProviderConfig(
        id="p1",
        name="p1",
        provider="openai",
        base_url="https://new.example.com/v1",
        api_key="new-key",
    )

    with patch.object(LLMProviderManager, "_load_config", lambda self: None), \
         patch.object(LLMProviderManager, "_save_config", lambda self: None):
        mgr = LLMProviderManager(config={})
        mgr._providers = {"p1": provider}

        patches = _patchedProviderClasses()
        for p in patches:
            p.start()
        try:
            inst1 = mgr._get_provider_instance("p1")
            assert inst1.api_key == "old-key"

            assert mgr.remove_provider("p1") is True
            mgr._providers = {"p1": replacement}
            inst2 = mgr._get_provider_instance("p1")

            assert inst2 is not inst1, "remove_provider 后同 id 新配置不得复用旧实例"
            assert inst2.api_key == "new-key"
            assert inst2.base_url == "https://new.example.com/v1"
        finally:
            for p in patches:
                p.stop()
