# -*- coding: utf-8 -*-
"""B1 · POST /api/v1/computer/command 受控 REST 面。

验收：鉴权（未登录拒）、白名单（未知命令 400）、走同一 FastPlan 链（授权/租户/digest
/审计）、前台租约互斥（controller_busy 409）、暂停位（desktop_paused 409）、
`NEUROVA_CU_LOCAL_COMMANDS=off` 关闭、跨租户暂停互不影响。
"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import desktop_pause
from neurova.computer_use import foreground_lease
from neurova.computer_use import mode_resolver as mr
from neurova.tool_executor import ToolExecutor


class _ScrollFixture:
    def __init__(self):
        self.calls = []
        self.audits = []

    async def fakeScroll(self, params):
        self.calls.append(dict(params))
        return {
            "success": True,
            "action_result": ar.build(
                "global_input", "unverifiable", delivery="foreground", retry="reobserve"
            ),
        }


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv("NEUROVA_CU_LOCAL_COMMANDS", "on")
    monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "off")
    monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "off")
    monkeypatch.delenv("NEUROVA_CU_MODE", raising=False)
    monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "tenant-a")
    monkeypatch.setattr("neurova.computer_use.runtime_policy.get_runtime_mode", lambda: "full")
    monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
    monkeypatch.setattr("neurova.computer_use.session_pool.get_default_desktop_pool", lambda: None)
    from neurova.computer_use import user_activity

    monkeypatch.setattr(user_activity, "lastInputAgeSeconds", lambda **kw: 999.0)
    monkeypatch.setattr(user_activity, "foregroundWindowTitle", lambda: "Idle")
    foreground_lease.resetForTest()
    desktop_pause.resetForTest()
    da.resetIssuedForTest()
    mr.resetCircuitForTest()
    fx = _ScrollFixture()
    monkeypatch.setattr(ToolExecutor, "_execute_computer_scroll", fx.fakeScroll)

    async def fakeEmit(self, *a, **k):
        return None

    async def fakeRefresh(self, *a, **k):
        return None

    monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
    monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fakeRefresh)
    monkeypatch.setattr(
        ToolExecutor,
        "_record_desktop_audit",
        lambda self, toolName, params, result, durationMs: fx.audits.append(
            (toolName, dict(params), bool(result.get("success") if isinstance(result, dict) else False))
        ),
    )
    yield fx
    foreground_lease.resetForTest()
    desktop_pause.resetForTest()


def _client(user=None):
    from neurova.api.endpoints import computer as computer_api

    app = FastAPI()
    app.include_router(computer_api.router, prefix="/api/v1/computer")
    if user is not None:
        app.dependency_overrides[computer_api.get_current_user] = lambda: user
    return TestClient(app)


class TestCommandEndpoint:
    def test_requiresAuthentication(self, env):
        client = _client(None)
        resp = client.post("/api/v1/computer/command", json={"text": "scroll down"})
        assert resp.status_code in (401, 403), resp.text
        assert env.calls == []

    def test_unknownCommandRejectedWithoutAction(self, env):
        client = _client({"user_id": "u1", "role": "user"})
        resp = client.post("/api/v1/computer/command", json={"text": "open notepad"})
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"]["code"] == "missing_params"
        assert env.calls == []

    def test_scrollDownExecutesThroughSharedChainAndAudits(self, env, monkeypatch):
        seen = {}
        origAuthorize = da.authorizePlan

        def spyAuthorize(plan, ctx):
            seen["digest"] = plan.digest
            seen["tenant"] = ctx.tenant_id
            seen["session"] = ctx.session_key
            return origAuthorize(plan, ctx)

        monkeypatch.setattr(da, "authorizePlan", spyAuthorize)
        client = _client({"user_id": "u1", "role": "user"})
        resp = client.post(
            "/api/v1/computer/command",
            json={"text": "scroll down", "session_id": "sess-cmd"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["success"] is True
        assert data["mode_reason"] == "local_command"
        assert data["local_command_source"] == "rest"
        assert data["anchor"]["action"] == "scroll"
        assert data["anchor"]["action_result"]["effect"] == "unverifiable"
        assert env.calls == [{"scroll_y": -3}]
        assert len(seen.get("digest") or "") == 64
        assert seen["tenant"] == "tenant-a"
        assert seen["session"] == "sess-cmd"
        assert any(item[0] == "computer_fast" and item[2] is True for item in env.audits)
        assert foreground_lease.currentOwner() is None, "请求结束须释放租约"

    def test_leaseBusyRejectsWithControllerBusy(self, env):
        token = foreground_lease.acquireForegroundLease("agent-session-1")
        assert token is not None
        try:
            client = _client({"user_id": "u1", "role": "user"})
            resp = client.post("/api/v1/computer/command", json={"text": "scroll down"})
            assert resp.status_code == 409, resp.text
            assert resp.json()["detail"]["code"] == "controller_busy"
            assert env.calls == []
        finally:
            foreground_lease.releaseForegroundLease(token)

    def test_pausedSessionRejectsWithDesktopPaused(self, env):
        desktop_pause.pauseSession("tenant-a", "rest-command", "user")
        client = _client({"user_id": "u1", "role": "user"})
        resp = client.post("/api/v1/computer/command", json={"text": "scroll down"})
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["code"] == "desktop_paused"
        assert env.calls == []

    def test_pauseIsTenantScoped(self, env):
        desktop_pause.pauseSession("tenant-b", "rest-command", "user")
        client = _client({"user_id": "u1", "role": "user"})
        resp = client.post("/api/v1/computer/command", json={"text": "scroll down"})
        assert resp.status_code == 200, resp.text
        assert env.calls == [{"scroll_y": -3}]

    def test_envOffDisablesEndpoint(self, env, monkeypatch):
        monkeypatch.setenv("NEUROVA_CU_LOCAL_COMMANDS", "off")
        client = _client({"user_id": "u1", "role": "user"})
        resp = client.post("/api/v1/computer/command", json={"text": "scroll down"})
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"]["code"] == "unsupported_method"
        assert env.calls == []

    def test_crossTenantTenantDerivedFromRequestIdentity(self, env, monkeypatch):
        seen = {}
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "tenant-b")
        origAuthorize = da.authorizePlan

        def spyAuthorize(plan, ctx):
            seen["tenant"] = ctx.tenant_id
            seen["digest"] = plan.digest
            return origAuthorize(plan, ctx)

        monkeypatch.setattr(da, "authorizePlan", spyAuthorize)
        client = _client({"user_id": "u2", "role": "user"})
        resp = client.post("/api/v1/computer/command", json={"text": "向下滚动 2"})
        assert resp.status_code == 200, resp.text
        assert seen["tenant"] == "tenant-b"
        assert len(seen["digest"]) == 64
        assert env.calls == [{"scroll_y": -2}]
