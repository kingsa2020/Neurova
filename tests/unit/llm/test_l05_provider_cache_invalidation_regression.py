"""M-?/L-05 回归测试：update_provider 改 api_key/base_url 后必须失效实例缓存。

红绿：无修复时 _provider_instances 把实例永久缓存，update_provider 改 key 后
不失效 → 第二次 _get_provider_instance 仍返回旧实例（api_key=="a"，即"填了 key 还是 401"）
→ 断言 inst2.api_key == "b" 失败（红）；修复后（update_provider 内 pop 缓存）→ 绿。

同根因第二层：运行态 `MultiModelLLMClient._clients` 同样缓存 ModelClient（含
api_key/base_url/compat），且配置变更入口不只在 provider 端点——模型删改、
凭据池 CRUD、import_config/reset_to_builtin/update_provider_metadata 都必经
manager，由 manager 统一失效两处缓存，任何调用方都不再漏刷。
"""

import asyncio
import json
import socket
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import neurova.llm.provider_manager as pm_mod
from neurova.llm.multi_model_client import MultiModelLLMClient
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


# ---------------------------------------------------------------------------
# 同根因第二层：运行态 MultiModelLLMClient._clients 必须随 manager 配置变更重建
# ---------------------------------------------------------------------------

@pytest.fixture
def isolatedRuntimeClients(monkeypatch):
    """隔离 MultiModelLLMClient 类级注册表，避免刷新碰到同进程其它实例。"""
    monkeypatch.setattr(MultiModelLLMClient, "_instance", None)
    monkeypatch.setattr(MultiModelLLMClient, "_instances", {})
    yield MultiModelLLMClient


def _isolatedManager(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMProviderManager, "_load_config", lambda self: None)
    monkeypatch.setattr(LLMProviderManager, "_save_config", lambda self: None)
    return LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})


def _provider(**overrides) -> ProviderConfig:
    kwargs = dict(
        id="p1",
        name="p1",
        provider="openai",
        base_url="https://old.example.com/v1",
        api_key="old-key",
        models=["m1"],
        default_model="m1",
    )
    kwargs.update(overrides)
    return ProviderConfig(**kwargs)


def _runtimeClient(manager: LLMProviderManager, scope: str = "l05-runtime") -> MultiModelLLMClient:
    return MultiModelLLMClient(provider_manager=manager, scope=scope)


def test_l05_updateProviderRefreshesRuntimeClients(monkeypatch, tmp_path, isolatedRuntimeClients):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {"p1": _provider()}
    mmc = _runtimeClient(manager, "l05-update")

    live = mmc.get_client("p1", "m1")
    assert live is not None
    assert live.client.config.api_key == "old-key"
    assert live.client.config.base_url == "https://old.example.com/v1"

    assert manager.update_provider(
        "p1", api_key="new-key", base_url="https://new.example.com/v1"
    ) is True

    rebuilt = mmc.get_client("p1", "m1")
    assert rebuilt is not None
    assert rebuilt is not live, "运行态 ModelClient 必须随 key/base_url 更新重建"
    assert rebuilt.client.config.api_key == "new-key"
    assert rebuilt.client.config.base_url == "https://new.example.com/v1"


def test_l05_updateCredentialRefreshesRuntimeClients(monkeypatch, tmp_path, isolatedRuntimeClients):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {"p1": _provider()}
    mmc = _runtimeClient(manager, "l05-cred-update")
    assert mmc.get_client("p1", "m1").client.config.api_key == "old-key"

    assert manager.update_credential("p1", "key-1", api_key="rotated-key") is True

    rebuilt = mmc.get_client("p1", "m1")
    assert rebuilt is not None
    assert rebuilt.client.config.api_key == "rotated-key", (
        "凭据池改 key 后运行态客户端仍持旧凭据实例（401 复现形态）"
    )


def test_l05_credentialPoolAddRemoveRefreshesRuntimeClients(
    monkeypatch, tmp_path, isolatedRuntimeClients
):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {"p1": _provider()}
    mmc = _runtimeClient(manager, "l05-cred-pool")
    assert "p1/m1" in mmc._clients

    added = manager.add_credential("p1", api_key="pool-key")
    assert added is not None
    assert "p1/m1" not in mmc._clients, "新增凭据后旧单 Key 缓存键不得残留"
    assert any(k.startswith("p1/m1#") for k in mmc._clients), "多凭据池客户端须带凭据后缀重建"

    assert manager.remove_credential("p1", added.credential_id) is True
    assert "p1/m1" in mmc._clients, "删回单凭据后须重建回存量键形态"
    assert not any(k.startswith("p1/m1#") for k in mmc._clients)


def test_l05_modelDeleteEvictsRuntimeClient(monkeypatch, tmp_path, isolatedRuntimeClients):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {
        "p1": _provider(models=["m1", "m2"], default_model="m1")
    }
    mmc = _runtimeClient(manager, "l05-model-delete")
    assert "p1/m1" in mmc._clients and "p1/m2" in mmc._clients

    # model.py::delete_model 走的正是 update_provider(models=...)
    assert manager.update_provider("p1", models=["m2"]) is True
    assert manager.get_provider("p1").default_model == "m2"

    assert "p1/m1" not in mmc._clients, "已删模型的运行态客户端不得残留"
    assert mmc.get_client("p1", "m1") is None
    assert mmc.get_client("p1", "m2") is not None
    assert (mmc._current_provider_id, mmc._current_model) == ("p1", "m2"), (
        "默认模型被删后当前活跃指针须跟随回落的 default_model"
    )
    assert [m["model"] for m in mmc.list_available_models() if m["is_current"]] == ["m2"]


def test_l05_modelRenameRebuildsRuntimeClients(monkeypatch, tmp_path, isolatedRuntimeClients):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {
        "p1": _provider(models=["m1", "m2"], default_model="m1")
    }
    mmc = _runtimeClient(manager, "l05-model-rename")
    assert "p1/m1" in mmc._clients

    # model.py::update_model 走 rename_model_entry → update_provider
    assert manager.rename_model_entry("p1", "m1", new_id="m1-v2") is True

    assert "p1/m1" not in mmc._clients, "改名后的旧模型 ID 客户端不得残留"
    assert "p1/m1-v2" in mmc._clients, "改名后的新模型 ID 客户端必须已重建"
    assert mmc.get_client("p1", "m1") is None
    assert mmc.get_client("p1", "m1-v2") is not None
    assert (mmc._current_provider_id, mmc._current_model) == ("p1", "m1-v2"), (
        "默认模型改名后当前活跃指针不得悬空在旧 ID"
    )
    assert [m["model"] for m in mmc.list_available_models() if m["is_current"]] == ["m1-v2"]


def test_l05_importConfigInvalidatesBothCaches(monkeypatch, tmp_path, isolatedRuntimeClients):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {"p1": _provider()}
    mmc = _runtimeClient(manager, "l05-import")

    patches = _patchedProviderClasses()
    for p in patches:
        p.start()
    try:
        oldInst = manager._get_provider_instance("p1")
        assert oldInst.api_key == "old-key"
        assert mmc.get_client("p1", "m1").client.config.api_key == "old-key"

        replacement = _provider(
            base_url="https://import.example.com/v1", api_key="import-key"
        )
        payload = json.dumps(
            {"providers": [replacement.to_dict()], "default_provider_id": "p1"}
        )
        assert manager.import_config(payload) is True

        newInst = manager._get_provider_instance("p1")
        assert newInst is not oldInst, "import_config 覆盖配置后实例缓存不得复用旧实例"
        assert newInst.api_key == "import-key"
        assert newInst.base_url == "https://import.example.com/v1"

        live = mmc.get_client("p1", "m1")
        assert live is not None
        assert live.client.config.api_key == "import-key"
        assert live.client.config.base_url == "https://import.example.com/v1"
    finally:
        for p in patches:
            p.stop()


def test_l05_resetToBuiltinInvalidatesBothCaches(monkeypatch, tmp_path, isolatedRuntimeClients):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {"p1": _provider()}
    mmc = _runtimeClient(manager, "l05-reset")

    def _loadReplacement():
        manager._providers["p1"] = _provider(
            base_url="https://builtin.example.com/v1", api_key="builtin-key"
        )

    manager._load_builtin_providers = _loadReplacement

    patches = _patchedProviderClasses()
    for p in patches:
        p.start()
    try:
        oldInst = manager._get_provider_instance("p1")
        assert oldInst.api_key == "old-key"
        assert mmc.get_client("p1", "m1").client.config.api_key == "old-key"

        manager.reset_to_builtin()

        newInst = manager._get_provider_instance("p1")
        assert newInst is not oldInst, "reset_to_builtin 重建配置后实例缓存不得复用旧实例"
        assert newInst.api_key == "builtin-key"

        live = mmc.get_client("p1", "m1")
        assert live is not None
        assert live.client.config.api_key == "builtin-key"
        assert live.client.config.base_url == "https://builtin.example.com/v1"
    finally:
        for p in patches:
            p.stop()


def test_l05_updateProviderMetadataRefreshesRuntimeClients(
    monkeypatch, tmp_path, isolatedRuntimeClients
):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {"p1": _provider()}
    mmc = _runtimeClient(manager, "l05-metadata")

    assert manager.update_provider_metadata(
        "p1", {"base_url": "https://metadata.example.com/v1"}
    ) is True

    live = mmc.get_client("p1", "m1")
    assert live is not None
    assert live.client.config.base_url == "https://metadata.example.com/v1"


def test_l05_removeProviderEvictsRuntimeClients(monkeypatch, tmp_path, isolatedRuntimeClients):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {
        "p1": _provider(),
        "p2": _provider(
            id="p2",
            name="p2",
            base_url="https://p2.example.com/v1",
            models=["m2"],
            default_model="m2",
        ),
    }
    mmc = _runtimeClient(manager, "l05-remove")
    assert "p1/m1" in mmc._clients
    assert mmc.set_active_model("p2", "m2") is True
    assert (mmc._current_provider_id, mmc._current_model) == ("p2", "m2")

    assert manager.remove_provider("p2") is True

    assert "p2/m2" not in mmc._clients, "被删服务商的运行态客户端不得残留"
    assert mmc.get_client("p2", "m2") is None
    assert (mmc._current_provider_id, mmc._current_model) == ("p1", "m1"), (
        "当前活跃服务商被删后须回落到存活服务商的客户端"
    )


def test_l05_mergeDiscoveredModelsRefreshesRuntimeClients(
    monkeypatch, tmp_path, isolatedRuntimeClients
):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {"p1": _provider()}
    manager.get_provider("p1").discovered_models = ["m2"]
    mmc = _runtimeClient(manager, "l05-merge-discovered")
    assert "p1/m1" in mmc._clients
    assert "p1/m2" not in mmc._clients

    assert manager.merge_discovered_models("p1", model_ids=["m2"]) == 1

    assert "m2" in manager.get_provider("p1").models
    assert "p1/m2" in mmc._clients, "合并发现模型后运行态须为新模型重建客户端"
    assert mmc.get_client("p1", "m2") is not None


def test_l05_discoverMergeRefreshesRuntimeClients(
    monkeypatch, tmp_path, isolatedRuntimeClients
):
    manager = _isolatedManager(monkeypatch, tmp_path)
    manager._providers = {"p1": _provider()}
    mmc = _runtimeClient(manager, "l05-discover-merge")
    assert "p1/m1" in mmc._clients
    assert "p1/m2" not in mmc._clients

    class _FakeDiscoveredModel:
        id = "m2"
        name = "m2"

        def to_dict(self):
            return {"id": self.id, "name": self.name}

    async def _fetchModels():
        return [_FakeDiscoveredModel()]

    fakeInstance = SimpleNamespace(fetch_models=_fetchModels)
    monkeypatch.setattr(manager, "_get_provider_instance", lambda _provider_id: fakeInstance)

    # 出网边界预检会解析 base_url 主机名；CI 沙箱无外网 DNS（old.example.com 不解析→
    # 被判 SSRF 拒绝，success=False）。用例测的是合并发现后的运行态缓存刷新，不是 SSRF，
    # 故把 DNS 解析钉成公网 IP（与 tests/unit/api/test_knowledge_import.py 同法）。
    def _publicDns(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _publicDns)
    result = asyncio.run(manager.discover_provider_models("p1", merge=True))

    assert result["success"] is True
    assert "m2" in manager.get_provider("p1").models
    assert "p1/m2" in mmc._clients, "发现并合并新模型后运行态须为新模型重建客户端"
    assert mmc.get_client("p1", "m2") is not None
