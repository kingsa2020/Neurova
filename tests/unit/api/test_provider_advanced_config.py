# -*- coding: utf-8 -*-
"""P1-3：Provider 高级配置必须读写同源（auth_method / headers / 生成参数）。

审计事实（2026-12-29 P1-3）：Web 前端「进阶配置」把 `auth_method`、自定义
`headers` 与生成参数塞进 `PUT /providers/{id}` 的 `config` 字典下发，成功后
立刻写回本地对象，界面显示“保存成功”；但后端 `ProviderConfig` 根本没有
这些字段，`update_provider` 也只消费 `add_model`，`ProviderInfo` 不回传这些
键——重进配置页即丢失，属于假保存。

本文件钉住四段判据：
1. 写侧：端点接受前端现行混合 `config` 形态与正式顶层字段，落库到
   `ProviderConfig` 并在持久化往返后保留；
2. 读侧：`GET /providers` 与 `GET /providers/{id}` 回带按协议解析后的
   `auth_method`、`headers`、`config`（生成参数），表单回填不再恒默认；
3. 清空/共存：完整保存时省略 `headers` 即清空（与前端当前载荷一致）；
   仅 `add_model` 指令不得抹掉既有高级配置；
4. 可达写面：`enabled/priority/default_model/models/description` 同步下发
   （审计 P1-3 同段要求，P3-5 同根因）。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from neurova.llm.provider_manager import LLMProviderManager


def _manager(tmp_path) -> LLMProviderManager:
    return LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})


def _addGateway(manager: LLMProviderManager, **kwargs):
    defaults = dict(
        name="Advanced Gateway",
        provider="openai",
        base_url="https://advanced.example/v1",
        api_key="sk-advanced",
        models=["m1"],
        default_model="m1",
    )
    defaults.update(kwargs)
    return manager.add_provider(**defaults)


def _callUpdate(manager, provider_id, body):
    """直调 update_provider 端点（与 test_provider_compat_declaration 同法）。"""
    import neurova.api.endpoints.provider as ep

    request = SimpleNamespace(state=SimpleNamespace(request_id="t"))
    original = ep._get_provider_manager
    ep._get_provider_manager = lambda current_user=None: manager
    try:
        return asyncio.run(ep.update_provider(request, provider_id, body, current_user=None))
    finally:
        ep._get_provider_manager = original


@pytest.fixture
def apiClient(tmp_path):
    """带认证 override 的 TestClient；manager 经端点单例入口注入。"""
    import neurova.api.endpoints.provider as ep
    from neurova.api.auth import get_current_user

    manager = _manager(tmp_path)
    app = FastAPI()
    app.include_router(ep.router, prefix="/providers")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "1",
        "username": "admin",
        "role": "admin",
    }
    original = ep._get_provider_manager
    ep._get_provider_manager = lambda current_user=None: manager
    try:
        yield TestClient(app), manager
    finally:
        ep._get_provider_manager = original


class TestAdvancedConfigWriteSide:
    def testFrontendMixedConfigBagIsPersisted(self, tmp_path):
        """前端现行载荷：`config = {...genParams, auth_method, headers}`。"""
        from neurova.api.endpoints.provider import UpdateProviderRequest

        manager = _manager(tmp_path)
        added = _addGateway(manager)

        _callUpdate(
            manager,
            added.id,
            UpdateProviderRequest(
                config={
                    "temperature": 0.25,
                    "max_tokens": 321,
                    "auth_method": "api_key",
                    "headers": {"X-App": "cli"},
                }
            ),
        )

        provider = manager.get_provider(added.id)
        assert provider.auth_method == "api_key"
        assert provider.headers == {"X-App": "cli"}
        assert provider.config == {"temperature": 0.25, "max_tokens": 321}
        assert "add_model" not in provider.config
        assert "auth_method" not in provider.config
        assert "headers" not in provider.config

    def testTopLevelFormalFieldsAlsoPersist(self, tmp_path):
        """正式契约：顶层 auth_method/headers + config=生成参数。"""
        from neurova.api.endpoints.provider import UpdateProviderRequest

        manager = _manager(tmp_path)
        added = _addGateway(manager)

        _callUpdate(
            manager,
            added.id,
            UpdateProviderRequest(
                auth_method="bearer",
                headers={"X-Tenant": "t1"},
                config={"top_p": 0.8},
            ),
        )

        provider = manager.get_provider(added.id)
        assert provider.auth_method == "bearer"
        assert provider.headers == {"X-Tenant": "t1"}
        assert provider.config == {"top_p": 0.8}

    def testFullSaveWithoutHeadersKeyClearsHeaders(self, tmp_path):
        """前端删除全部自定义 header 后不再下发 headers 键（只带 auth_method）。"""
        from neurova.api.endpoints.provider import UpdateProviderRequest

        manager = _manager(tmp_path)
        added = _addGateway(manager)
        _callUpdate(
            manager,
            added.id,
            UpdateProviderRequest(
                config={"auth_method": "api_key", "headers": {"X-App": "cli"}, "temperature": 0.2}
            ),
        )
        assert manager.get_provider(added.id).headers == {"X-App": "cli"}

        _callUpdate(
            manager,
            added.id,
            UpdateProviderRequest(config={"auth_method": "bearer", "temperature": 0.4}),
        )

        provider = manager.get_provider(added.id)
        assert provider.headers == {}
        assert provider.auth_method == "bearer"
        assert provider.config == {"temperature": 0.4}

    def testAddModelCommandDoesNotWipeAdvancedConfig(self, tmp_path):
        """仅 add_model 指令（前端添加模型入口）不得触碰既有高级配置。"""
        from neurova.api.endpoints.provider import UpdateProviderRequest

        manager = _manager(tmp_path)
        added = _addGateway(manager)
        _callUpdate(
            manager,
            added.id,
            UpdateProviderRequest(
                config={
                    "auth_method": "api_key",
                    "headers": {"X-App": "cli"},
                    "temperature": 0.33,
                }
            ),
        )

        _callUpdate(
            manager,
            added.id,
            UpdateProviderRequest(config={"add_model": "m2", "add_model_name": "Model 2"}),
        )

        provider = manager.get_provider(added.id)
        assert "m2" in provider.models
        assert provider.auth_method == "api_key"
        assert provider.headers == {"X-App": "cli"}
        assert provider.config == {"temperature": 0.33}

    def testInvalidAuthMethodRejectedWithFourHundred(self, tmp_path):
        from neurova.api.endpoints.provider import UpdateProviderRequest

        manager = _manager(tmp_path)
        added = _addGateway(manager)
        original = added.auth_method

        with pytest.raises(HTTPException) as raised:
            _callUpdate(
                manager,
                added.id,
                UpdateProviderRequest(config={"auth_method": "digest"}),
            )

        assert raised.value.status_code == 400
        assert "auth_method" in str(raised.value.detail)
        assert manager.get_provider(added.id).auth_method == original, "拒绝不得半写"

    def testCreateProviderForwardsAdvancedConfig(self, apiClient):
        client, manager = apiClient
        resp = client.post(
            "/providers",
            json={
                "name": "Created Gateway",
                "provider_type": "openai",
                "base_url": "https://created.example/v1",
                "api_key": "sk-created",
                "auth_method": "api_key",
                "headers": {"X-Create": "yes"},
                "config": {"temperature": 0.15},
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["auth_method"] == "api_key"
        assert data["headers"] == {"X-Create": "yes"}
        assert data["config"] == {"temperature": 0.15}
        stored = manager.get_provider(data["provider_id"])
        assert stored.auth_method == "api_key"
        assert stored.headers == {"X-Create": "yes"}
        assert stored.config == {"temperature": 0.15}


class TestAdvancedConfigReadSide:
    def testGetProviderReturnsAdvancedFields(self, apiClient):
        client, manager = apiClient
        added = _addGateway(manager)
        _callUpdate(
            manager,
            added.id,
            __import__(
                "neurova.api.endpoints.provider", fromlist=["UpdateProviderRequest"]
            ).UpdateProviderRequest(
                config={"auth_method": "api_key", "headers": {"X-App": "cli"}, "temperature": 0.22}
            ),
        )

        resp = client.get(f"/providers/{added.id}")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["auth_method"] == "api_key"
        assert data["headers"] == {"X-App": "cli"}
        assert data["config"] == {"temperature": 0.22}

    def testListProvidersReturnsAdvancedFieldsAndProtocolDefault(self, apiClient):
        client, manager = apiClient
        added = _addGateway(manager)
        # anthropic 协议未显式配置时按协议默认 api_key（必须稳定回传，表单回填一致）
        anthropic = _addGateway(
            manager, name="Anthropic GW", provider="anthropic", base_url="https://anth.example"
        )

        resp = client.get("/providers")
        assert resp.status_code == 200, resp.text
        by_id = {p["provider_id"]: p for p in resp.json()}
        assert by_id[added.id]["auth_method"] == "bearer"
        assert by_id[added.id]["headers"] == {}
        assert by_id[added.id]["config"] == {}
        assert by_id[anthropic.id]["auth_method"] == "api_key"

    def testPersistenceRoundTripKeepsAdvancedFields(self, tmp_path):
        from neurova.api.endpoints.provider import UpdateProviderRequest

        manager = _manager(tmp_path)
        added = _addGateway(manager)
        _callUpdate(
            manager,
            added.id,
            UpdateProviderRequest(
                config={"auth_method": "api_key", "headers": {"X-App": "cli"}, "temperature": 0.6}
            ),
        )

        reloaded = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
        provider = reloaded.get_provider(added.id)
        assert provider is not None
        assert provider.auth_method == "api_key"
        assert provider.headers == {"X-App": "cli"}
        assert provider.config == {"temperature": 0.6}


class TestReachableWriteSurface:
    def testManagerSupportedFieldsAreReachableFromEndpoint(self, tmp_path):
        """P1-3 同段要求：enabled/priority/default_model/models/description 可达。"""
        from neurova.api.endpoints.provider import UpdateProviderRequest

        manager = _manager(tmp_path)
        added = _addGateway(manager, models=["m1", "m2"])

        _callUpdate(
            manager,
            added.id,
            UpdateProviderRequest(
                enabled=False,
                priority=7,
                default_model="m2",
                models=["m1", "m2", "m3"],
                description="自定义说明",
            ),
        )

        provider = manager.get_provider(added.id)
        assert provider.enabled is False
        assert provider.priority == 7
        assert provider.default_model == "m2"
        assert provider.models == ["m1", "m2", "m3"]
        assert provider.description == "自定义说明"

        resp = None
        manager.update_provider(added.id, enabled=True)
        api_app = FastAPI()
        import neurova.api.endpoints.provider as ep
        from neurova.api.auth import get_current_user

        api_app.include_router(ep.router, prefix="/providers")
        api_app.dependency_overrides[get_current_user] = lambda: {
            "user_id": "1",
            "username": "admin",
            "role": "admin",
        }
        original = ep._get_provider_manager
        ep._get_provider_manager = lambda current_user=None: manager
        try:
            resp = TestClient(api_app).get(f"/providers/{added.id}")
        finally:
            ep._get_provider_manager = original
        assert resp.status_code == 200
        data = resp.json()
        assert data["enabled"] is True
        assert data["priority"] == 7
        assert data["default_model"] == "m2"
        assert data["description"] == "自定义说明"
