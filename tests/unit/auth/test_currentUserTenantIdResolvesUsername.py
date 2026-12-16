# -*- coding: utf-8 -*-
"""A03-01 红灯：`currentUserTenantId()` 必须先把 JWT sub（数字账号 id）解析成
username，再走部门名册（名册按 username 记账）。

根因：身份通道装的是 JWT sub（numeric id），`currentUserTenantId()` 直接把
id 传给 `resolveUserDepartment(username)` → 永远查不到组 → 恒返回 default；
审批同租户闸/蜂群派活租户闸/run 帧租户闸全部退化为恒真或恒假。
`approval_chain._deciderTenant(actor)` 同一根因（actor 也可能是 id）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture
def fakeUserModel(monkeypatch):
    import neurova.auth.user_model as user_model

    class _Model:
        def get_user_by_id(self, user_id):
            return SimpleNamespace(id=user_id, username="alice") if user_id == 42 else None

    monkeypatch.setattr(user_model, "UserModel", _Model)


def testCurrentUserTenantIdResolvesIdToUsername(monkeypatch, fakeUserModel):
    from neurova.auth import user_group_model
    from neurova.core import identity_context

    seen = []

    def fakeResolve(username, **kw):
        seen.append(username)
        return {"tenant_id": "dept-root" if username == "alice" else "default"}

    monkeypatch.setattr(user_group_model, "resolveUserDepartment", fakeResolve)
    monkeypatch.setattr(identity_context, "get_request_user_id", lambda: "42")

    assert user_group_model.currentUserTenantId() == "dept-root"
    assert seen == ["alice"], f"身份通道的数字 id 未先换成 username：{seen}"


def testDeciderTenantResolvesIdToUsername(monkeypatch, fakeUserModel):
    from neurova.agent import approval_chain
    from neurova.auth import user_group_model

    seen = []

    def fakeResolve(username, **kw):
        seen.append(username)
        return {"tenant_id": "dept-root" if username == "alice" else "default"}

    monkeypatch.setattr(user_group_model, "resolveUserDepartment", fakeResolve)

    assert approval_chain._deciderTenant("42") == "dept-root"
    assert seen == ["alice"], f"裁决人数字 id 未先换成 username：{seen}"


def testUnknownIdFallsBackToDefault(monkeypatch, fakeUserModel):
    from neurova.auth import user_group_model
    from neurova.core import identity_context

    monkeypatch.setattr(
        user_group_model,
        "resolveUserDepartment",
        lambda username, **kw: {"tenant_id": "default"},
    )
    monkeypatch.setattr(identity_context, "get_request_user_id", lambda: "999")

    assert user_group_model.currentUserTenantId() == "default"


def testRemoteBackendTenantForOwnerResolvesIdToUsername(monkeypatch, fakeUserModel):
    from neurova.auth import user_group_model
    from neurova.computer_use import remote_backend

    seen = []

    def fakeResolve(username, **kw):
        seen.append(username)
        return {"tenant_id": "dept-root" if username == "alice" else "default"}

    monkeypatch.setattr(user_group_model, "resolveUserDepartment", fakeResolve)

    assert remote_backend._tenantForOwner("42") == "dept-root"
    assert seen == ["alice"], f"remote_backend 数字 id 未先换成 username：{seen}"


def testMcpEndpointTenantResolvesIdToUsername(monkeypatch, fakeUserModel):
    from neurova.auth import user_group_model
    from neurova.tool_layers.mcp_client import MCPToolClient
    import neurova.remote_exec.registry as registry_mod

    seen = []

    def fakeResolve(username, **kw):
        seen.append(username)
        return {"tenant_id": "dept-root" if username == "alice" else "default"}

    monkeypatch.setattr(user_group_model, "resolveUserDepartment", fakeResolve)

    class _Reg:
        def __init__(self):
            self.rows = []

        def registerEndpoint(self, ep):
            self.rows.append(ep)
            return ep

    reg = _Reg()
    monkeypatch.setattr(registry_mod, "getRemoteEndpointRegistry", lambda: reg)

    client = MCPToolClient(user_id="42")
    client._registerRemoteEndpoint("srv1", {"transport": "stdio", "command": "echo"})

    assert seen == ["alice"], f"mcp_client 端点登记数字 id 未先换成 username：{seen}"
    assert len(reg.rows) == 1
    assert reg.rows[0].tenantId == "dept-root"
