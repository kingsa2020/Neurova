# -*- coding: utf-8 -*-
"""F-29：builder /build 真实创建 Agent（current_user 属主、持久登记），列表按属主隔离且跨重建可读。"""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.agent_config import AgentConfigManager
from neurova.api.endpoints import builder as builderModule
from neurova.api.endpoints import get_app_state, set_app_state


class FakeConfigManager(AgentConfigManager):
    def __init__(self, config_dir):
        super().__init__(config_dir=config_dir)


def _installFakes(monkeypatch, tmp_path):
    captured = {}

    class FakeAgentConfig:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.__dict__.update(kwargs)

    class FakeAgent:
        def __init__(self, config):
            self.config = config

    import neurova.agent_core as agentCore
    import neurova.agent_config as agentConfigModule
    from neurova.api.endpoints import agent as agentEndpoint

    manager = FakeConfigManager(tmp_path / "agents")
    monkeypatch.setattr(agentConfigModule, "get_config_manager", lambda: manager)
    monkeypatch.setattr(agentCore, "AgentConfig", FakeAgentConfig)
    monkeypatch.setattr(agentCore, "Agent", FakeAgent)
    monkeypatch.setattr(agentEndpoint, "get_agent_from_state", lambda agentId: get_app_state().get("agents", {}).get(agentId))
    monkeypatch.setattr(agentEndpoint, "get_agent_workspace_dir", lambda agentId: tmp_path / "ws" / agentId)
    monkeypatch.setattr(agentEndpoint, "_creatorDeptGroupId", lambda currentUser: None)
    monkeypatch.setattr(agentEndpoint, "_save_agent_config", lambda agent: None)
    monkeypatch.setattr(agentEndpoint, "set_agent_owner", lambda agentId, owner: None)
    monkeypatch.setattr(agentEndpoint, "agent_to_info", lambda agent: {
        "agent_id": agent.config.agent_id, "name": agent.config.name,
        "model": getattr(agent.config, "llm_model", ""),
        "provider": getattr(agent.config, "llm_provider", ""),
        "owner_user_id": getattr(agent.config, "owner_user_id", None),
        "created_at": "2026-12-19T00:00:00",
    })
    previous = get_app_state()
    set_app_state({"agents": {}})
    return manager, captured, previous


def _useUser(app, userId):
    from neurova.api.auth import get_current_user

    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": userId, "username": userId, "role": "user"}


def testBuildCreatesRealOwnedAgentAndPersists(monkeypatch, tmp_path):
    manager, captured, previous = _installFakes(monkeypatch, tmp_path)
    app = FastAPI()
    app.include_router(builderModule.router, prefix="/api/v1/builder")
    _useUser(app, "u-owner")
    c = TestClient(app)
    try:
        resp = c.post("/api/v1/builder/build", json={
            "name": "BuiltA", "template_id": "coder",
            "system_prompt": "You are code.", "personality": "Precise",
        })
    finally:
        set_app_state(previous if previous is not None else {})
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    agentId = data["agent_id"]
    assert data["user_id"] == "u-owner"
    assert data["system_prompt"] == "You are code."
    assert data["status"] == "active"

    rec = manager.get_agent(agentId)
    assert rec is not None, "builder 未真实创建/登记 Agent"
    assert rec.get("owner_user_id") == "u-owner", "登记属主未取 current_user"
    assert (rec.get("config") or {}).get("system_prompt") == "You are code."
    assert captured.get("constitution") == "You are code."
    assert captured.get("personality") == "Precise"


def testListBuiltAgentsScopedToCurrentUser(monkeypatch, tmp_path):
    manager, _captured, previous = _installFakes(monkeypatch, tmp_path)
    app = FastAPI()
    app.include_router(builderModule.router, prefix="/api/v1/builder")
    _useUser(app, "u-owner")
    c = TestClient(app)
    try:
        created = c.post("/api/v1/builder/build", json={"name": "Mine"}).json()["data"]
        _useUser(app, "u-other")
        listedOther = c.get("/api/v1/builder/agents").json()["data"]
        _useUser(app, "u-owner")
        listedOwner = c.get("/api/v1/builder/agents").json()["data"]
    finally:
        set_app_state(previous if previous is not None else {})

    assert listedOther["agents"] == [], f"他人可见构建记录: {listedOther}"
    assert any(a["agent_id"] == created["agent_id"] for a in listedOwner["agents"])
