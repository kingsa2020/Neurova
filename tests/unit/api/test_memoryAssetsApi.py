# -*- coding: utf-8 -*-
"""P0-2 记忆资产 API 测试：服务端身份、ACL 与 Loadout 路径。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import memory_assets_api
from neurova.api.auth import get_current_user


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_ASSETS_DB", str(tmp_path / "assets.db"))
    from neurova.core.memory_asset_store import resetMemoryAssetStoreForTests

    resetMemoryAssetStoreForTests()
    app = FastAPI()
    app.include_router(memory_assets_api.router, prefix="/v1")
    current = {
        "user_id": "alice",
        "username": "alice",
        "role": "user",
        "neuser_id": "alice",
        "tenant_id": "t1",
    }
    app.dependency_overrides[get_current_user] = lambda: current
    client = TestClient(app)
    client.current_identity = current
    yield client
    resetMemoryAssetStoreForTests()


def _switch(client, user_id: str, role: str = "user", tenant_id: str = "t1"):
    client.current_identity.clear()
    client.current_identity.update({
        "user_id": user_id,
        "username": user_id,
        "role": role,
        "neuser_id": user_id,
        "tenant_id": tenant_id,
    })


def _create(client, **overrides):
    body = {
        "asset_type": "chat_memory",
        "name": "Alice 记忆",
        "description": "d",
        "content_text": "正文",
        "visibility": "private",
    }
    body.update(overrides)
    return client.post("/v1/memory-assets", json=body)


def testCreateDerivesOwnerFromTokenAndIgnoresBodyIdentity(client):
    resp = _create(client, owner_user_id="mallory", tenant_id="evil")
    assert resp.status_code == 200, resp.text
    asset = resp.json()
    assert asset["owner_user_id"] == "alice"
    assert asset["tenant_id"] == "t1"
    assert "owner_user_id" not in asset.get("metadata", {})


def testPrivateAssetHiddenFromOtherUser(client):
    asset = _create(client).json()
    _switch(client, "bob")
    assert client.get(f"/v1/memory-assets/{asset['asset_id']}").status_code == 404
    listing = client.get("/v1/memory-assets")
    assert listing.status_code == 200 and listing.json()["total"] == 0


def testTeamAssetReadableWithinTenantAndAdminCanUpdate(client):
    asset = _create(client, visibility="team").json()
    _switch(client, "bob")
    assert client.get(f"/v1/memory-assets/{asset['asset_id']}").status_code == 200
    assert client.patch(f"/v1/memory-assets/{asset['asset_id']}", json={"name": "x"}).status_code == 403
    _switch(client, "admin", role="admin")
    assert client.patch(f"/v1/memory-assets/{asset['asset_id']}", json={"name": "x"}).status_code == 200


def testBindAndLoadoutFlow(client, monkeypatch):
    # 注册属主关系（真实环境由 agent 配置/登记面提供；此处只注入归属解析结果）
    monkeypatch.setattr(memory_assets_api, "agentOwnerById", lambda agent_id: "alice" if agent_id == "agt-1" else None)
    asset = _create(client, visibility="private", content_text="规则：先读档").json()
    bind = client.post(
        f"/v1/memory-assets/{asset['asset_id']}/bind",
        json={"agent_id": "agt-1", "injection_mode": "direct", "priority": 75},
    )
    assert bind.status_code == 200, bind.text
    assert bind.json()["agent_id"] == "agt-1"
    loadout = client.get("/v1/memory-assets/loadout/agt-1")
    assert loadout.status_code == 200, loadout.text
    data = loadout.json()
    assert data["agent_id"] == "agt-1"
    assert len(data["items"]) == 1
    assert "先读档" in data["blocks"][0]
    # 绑定后非属主同租户用户不自动获得 private 读取权；无 agent 属主权也不可读 loadout
    _switch(client, "bob")
    assert client.get("/v1/memory-assets/loadout/agt-1").status_code == 403


def testAclGrantAndRevoke(client):
    asset = _create(client, visibility="restricted").json()
    _switch(client, "bob")
    assert client.get(f"/v1/memory-assets/{asset['asset_id']}").status_code == 404
    _switch(client, "alice")
    grant = client.post(
        f"/v1/memory-assets/{asset['asset_id']}/acl",
        json={"principal_type": "user", "principal_id": "bob", "permission": "read"},
    )
    assert grant.status_code == 200, grant.text
    _switch(client, "bob")
    assert client.get(f"/v1/memory-assets/{asset['asset_id']}").status_code == 200
    _switch(client, "alice")
    revoke = client.request(
        "DELETE", f"/v1/memory-assets/{asset['asset_id']}/acl",
        params={"principal_type": "user", "principal_id": "bob", "permission": "read"},
    )
    assert revoke.status_code == 200, revoke.text
    _switch(client, "bob")
    assert client.get(f"/v1/memory-assets/{asset['asset_id']}").status_code == 404
