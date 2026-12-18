# -*- coding: utf-8 -*-
"""F-32：agent.py provider/new_model 运算符优先级修复与 create_agent HTTPException 透传。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from neurova.api.endpoints import agent as agentModule
from neurova.api.endpoints import get_app_state, set_app_state


def _request():
    return SimpleNamespace(state=SimpleNamespace(request_id="rid-f32"))


class FakeConfigManager:
    def __init__(self):
        self.created = []
        self.updated = []

    def create_agent(self, **kwargs):
        self.created.append(kwargs)
        return True

    def get_agent(self, agentId):
        return {}

    def update_agent(self, agentId, updates):
        self.updated.append((agentId, updates))
        return True


def testCreateAgentProviderFromBodySurvivesEmptyConfig(monkeypatch, tmp_path):
    captured = {}

    class FakeAgentConfig:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.__dict__.update(kwargs)

    class FakeAgent:
        def __init__(self, config):
            self.config = config

    import neurova.agent_core as agentCore
    monkeypatch.setattr(agentCore, "AgentConfig", FakeAgentConfig)
    monkeypatch.setattr(agentCore, "Agent", FakeAgent)
    monkeypatch.setattr(agentModule, "get_agent_from_state", lambda agentId: None)
    monkeypatch.setattr(agentModule, "get_agent_workspace_dir", lambda agentId: tmp_path / agentId)
    monkeypatch.setattr(agentModule, "_creatorDeptGroupId", lambda currentUser: None)
    monkeypatch.setattr(agentModule, "_save_agent_config", lambda agent: None)
    monkeypatch.setattr(agentModule, "set_agent_owner", lambda agentId, owner: None)
    monkeypatch.setattr(agentModule, "agent_to_info",
                        lambda agent: {"agent_id": agent.config.agent_id, "name": agent.config.name})
    manager = FakeConfigManager()
    monkeypatch.setattr(agentModule, "get_agent_config_manager", lambda: manager)
    previous = get_app_state()
    set_app_state({"agents": {}})
    try:
        body = agentModule.CreateAgentRequest(
            agent_id="f32a", name="A", provider="provider-x", config={},
        )
        asyncio.run(agentModule.create_agent(
            _request(), body, current_user={"user_id": "u1", "role": "admin", "username": "u1"},
        ))
    finally:
        set_app_state(previous if previous is not None else {})

    assert captured["llm_provider"] == "provider-x", "空 config 时 body.provider 被优先级 bug 丢弃"
    assert manager.created and manager.created[0]["config"]["provider"] == "provider-x"


def testCreateAgentDuplicateIdRaises409Not500(monkeypatch):
    previous = get_app_state()
    set_app_state({"agents": {"dup": object()}})
    try:
        body = agentModule.CreateAgentRequest(agent_id="dup", name="Dup")
        with pytest.raises(HTTPException) as exc:
            asyncio.run(agentModule.create_agent(
                _request(), body,
                current_user={"user_id": "u1", "role": "admin", "username": "u1"},
            ))
    finally:
        set_app_state(previous if previous is not None else {})
    assert exc.value.status_code == 409


def testUpdateAgentUsesBodyModelWithoutLlmConfig(monkeypatch):
    captured = {}

    class FakeLLMClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    import neurova.agent_core as agentCore
    import neurova.llm.multi_model_client as multiModel
    monkeypatch.setattr(agentCore, "AgentLLMClient", FakeLLMClient)
    monkeypatch.setattr(multiModel, "scope_for_owner", lambda owner: None)
    monkeypatch.setattr(agentModule, "_save_agent_config", lambda agent: None)
    manager = FakeConfigManager()
    monkeypatch.setattr(agentModule, "get_agent_config_manager", lambda: manager)
    monkeypatch.setattr(agentModule, "agent_to_info",
                        lambda agent: {"agent_id": agent.config.agent_id, "name": agent.config.name})

    config = SimpleNamespace(
        agent_id="f32u", name="U", llm_provider="", owner_user_id="u1",
        group_id=None, personality="", constitution="", description="",
    )
    assert not hasattr(config, "llm_config")
    agent = SimpleNamespace(config=config, llm_client=object())
    monkeypatch.setattr(agentModule, "get_agent_from_state", lambda agentId: agent)
    monkeypatch.setattr(agentModule, "resolve_agent_owner", lambda agentId, state_agent=None: "u1")
    monkeypatch.setattr(agentModule, "can_access_agent", lambda userId, role, owner: True)

    body = agentModule.UpdateAgentRequest(model="m-new")
    asyncio.run(agentModule.update_agent(
        _request(), "f32u", body,
        current_user={"user_id": "u1", "role": "admin", "username": "u1"},
    ))

    assert captured.get("model") == "m-new", "无 llm_config 时 body.model 被优先级 bug 回退为 auto"
