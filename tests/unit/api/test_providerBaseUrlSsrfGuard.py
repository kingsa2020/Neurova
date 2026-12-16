# -*- coding: utf-8 -*-
"""A09-01 红灯：provider `base_url` 必须过 url_guard（SSRF 边界）。

根因：provider 创建/更新接受任意 base_url，`discover_provider_models` →
`instance.fetch_models()` 直接向 base_url 发 HTTP；`neurova/llm/` 下没有任何
url_guard 调用 → 任意登录用户把 base_url 指向 127.0.0.1/内网服务，即可把
对方 JSON 当“模型列表”读回。修复：创建/更新时校验 base_url（可信主机经
NEUROVA_SSRF_ALLOWLIST 放行），每次出站 fetch 前复检（防 DNS 重绑定）。
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def endpoint_env():
    from neurova.api.endpoints import provider as provider_ep

    mgr = MagicMock()
    provider = MagicMock()
    provider.id = "p1"
    provider.name = "P"
    provider.provider = "openai"
    provider.base_url = "http://127.0.0.1:9527/api/v1"
    provider.enabled = True
    provider.health_status = "unknown"
    provider.models = []
    provider.api_key = "sk-test-123"
    provider.owner_scope = "admin"
    provider.shared_globally = False
    provider.shared_models = []
    provider.weight = 1.0
    provider.embedding_model = None
    mgr.get_provider.return_value = provider
    mgr.list_providers.return_value = [provider]

    app = FastAPI()
    app.include_router(provider_ep.router, prefix="/api/v1/providers")
    app.dependency_overrides[provider_ep.get_current_user] = lambda: {
        "user_id": "admin1", "username": "admin", "role": "admin", "neuser_id": "admin1",
    }
    with patch.object(provider_ep, "_get_provider_manager", return_value=mgr):
        yield TestClient(app), mgr, provider


def testCreateProviderRejectsInternalBaseUrl(endpoint_env):
    client, mgr, _ = endpoint_env
    r = client.post(
        "/api/v1/providers",
        json={
            "name": "evil", "provider_type": "openai",
            "base_url": "http://127.0.0.1:9527/api/v1", "api_key": "sk-x",
        },
    )
    assert r.status_code == 400, f"内网 base_url 未被拒：{r.status_code} {r.text[:160]}"
    mgr.add_provider.assert_not_called()


def testUpdateProviderRejectsMetadataBaseUrl(endpoint_env):
    client, mgr, _ = endpoint_env
    r = client.put(
        "/api/v1/providers/p1",
        json={"base_url": "http://169.254.169.254/latest/meta-data"},
    )
    assert r.status_code == 400, f"元数据地址 base_url 未被拒：{r.status_code} {r.text[:160]}"
    mgr.update_provider.assert_not_called()


def testDiscoverModelsRechecksBaseUrlBeforeFetch(endpoint_env):
    client, mgr, _ = endpoint_env
    r = client.get("/api/v1/providers/p1/models/discover")
    assert r.status_code == 400, f"discover 未在 fetch 前拦下内网 base_url：{r.status_code} {r.text[:160]}"
    mgr.discover_provider_models.assert_not_called()


def testCreateProviderAcceptsPublicBaseUrl(endpoint_env):
    client, mgr, _ = endpoint_env
    r = client.post(
        "/api/v1/providers",
        json={
            "name": "ok", "provider_type": "openai",
            "base_url": "https://8.8.8.8/v1", "api_key": "sk-x",
        },
    )
    assert r.status_code != 400, r.text[:160]
    mgr.add_provider.assert_called_once()


def testTrustedHostAllowlistPermitsLocalProvider(monkeypatch):
    monkeypatch.setenv("NEUROVA_SSRF_ALLOWLIST", "127.0.0.1")
    from neurova.llm.provider_manager import assertProviderBaseUrlAllowed

    assertProviderBaseUrlAllowed("http://127.0.0.1:9527/v1")  # 不抛


@pytest.mark.asyncio
async def testManagerDiscoverBlocksInternalBaseUrlWithoutOutbound(monkeypatch, tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager, reset_provider_manager
    from neurova.llm.providers.types import ModelInfo

    reset_provider_manager()
    mgr = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    p = mgr.add_provider(
        name="T", provider="openai", base_url="https://8.8.8.8/v1",
        api_key="sk-test-123", models=["existing"],
    )
    p.base_url = "http://127.0.0.1:9527/api/v1"

    called = []

    class _Inst:
        async def fetch_models(self):
            called.append(1)
            return [ModelInfo(id="secret-internal", name="secret")]

    monkeypatch.setattr(mgr, "_get_provider_instance", lambda pid: _Inst())
    try:
        result = await mgr.discover_provider_models(p.id)
        assert called == [], "内网 base_url 仍发起了出站 fetch"
        assert result["success"] is False, result
        assert result["error_kind"] == "configuration", result
        assert "base_url" in (result.get("message") or ""), result
    finally:
        reset_provider_manager()


@pytest.mark.asyncio
async def testManagerCheckConnectionBlocksInternalBaseUrl(monkeypatch, tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager, reset_provider_manager

    reset_provider_manager()
    mgr = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    p = mgr.add_provider(
        name="T", provider="openai", base_url="https://8.8.8.8/v1",
        api_key="sk-test-123", models=["m"],
    )
    p.base_url = "http://10.0.0.5/v1"

    called = []

    class _Inst:
        async def check_connection(self):
            called.append(1)
            from neurova.llm.provider_manager import ConnectionResult
            return ConnectionResult(success=True)

    monkeypatch.setattr(mgr, "_get_provider_instance", lambda pid: _Inst())
    try:
        result = await mgr.check_provider_connection(p.id)
        assert called == [], "内网 base_url 仍发起了连接检查"
        assert result.success is False and "base_url" in (result.error or ""), result
    finally:
        reset_provider_manager()


@pytest.mark.asyncio
async def testManagerFilterModelsBlocksInternalBaseUrl(monkeypatch, tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager, reset_provider_manager

    reset_provider_manager()
    mgr = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    p = mgr.add_provider(
        name="T", provider="openai", base_url="https://8.8.8.8/v1",
        api_key="sk-test-123", models=["m"],
    )
    p.base_url = "http://10.0.0.5/v1"
    called = []

    class _Inst:
        async def fetch_models(self):
            called.append(1)
            return []

    monkeypatch.setattr(mgr, "_get_provider_instance", lambda pid: _Inst())
    try:
        with pytest.raises(ValueError, match="base_url|禁止|仅支持"):
            await mgr.filter_provider_models(p.id)
        assert called == [], "内网 base_url 仍发起了模型筛选 fetch"
    finally:
        reset_provider_manager()


@pytest.mark.asyncio
async def testManagerCheckModelConnectionBlocksInternalBaseUrl(monkeypatch, tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager, reset_provider_manager

    reset_provider_manager()
    mgr = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    p = mgr.add_provider(
        name="T", provider="openai", base_url="https://8.8.8.8/v1",
        api_key="sk-test-123", models=["m"],
    )
    p.base_url = "http://10.0.0.5/v1"
    called = []

    class _Inst:
        async def check_model_connection(self, model_id):
            called.append(1)
            from neurova.llm.provider_manager import ConnectionResult
            return ConnectionResult(success=True)

    monkeypatch.setattr(mgr, "_get_provider_instance", lambda pid: _Inst())
    try:
        result = await mgr.check_model_connection("m", provider_id=p.id)
        assert called == [], "内网 base_url 仍发起了模型连接检查"
        assert result.success is False and "base_url" in (result.error or ""), result
    finally:
        reset_provider_manager()
