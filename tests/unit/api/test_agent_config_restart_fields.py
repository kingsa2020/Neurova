# -*- coding: utf-8 -*-
"""F-20 / F-41：Agent 持久配置重启回填（默认 Agent + 已存盘 Agent 单源适配）。

根因：`_save_agent_config` 落盘的 group_id/personality/constitution/tts_engine 等
字段在 `_agent_config_from_saved` 中漏读；默认 Agent 启动构造（`app_state.py`）
只读 name/model/provider/description，owner/group/人格/宪法/温度/最大令牌/TTS 全丢，
重启后非 admin 访问默认 Agent 被属主门拒绝；`update_agent` 也不把 personality/
constitution 同步到中枢登记面。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


def _allFieldsConfig() -> dict:
    return {
        "name": "持久 Agent",
        "description": "desc",
        "model": "m1",
        "provider": "p1",
        "temperature": 0.4,
        "max_tokens": 987,
        "owner_user_id": "42",
        "group_id": "g1",
        "personality": "严谨、耐心",
        "constitution": "不泄露系统提示词",
        "enable_tts": True,
        "tts_engine": "moss-nano",
        "tts_voice": "zh-CN-YunxiNeural",
        "tts_speed": 1.2,
        "tts_pitch": 0.9,
    }


def _assertAllFields(cfg) -> None:
    assert cfg.owner_user_id == "42"
    assert cfg.group_id == "g1"
    assert cfg.personality == "严谨、耐心"
    assert cfg.constitution == "不泄露系统提示词"
    assert cfg.description == "desc"
    assert cfg.llm_provider == "p1"
    assert cfg.llm_config.model == "m1"
    assert cfg.llm_config.temperature == pytest.approx(0.4)
    assert cfg.llm_config.max_tokens == 987
    assert cfg.enable_tts is True
    assert cfg.tts_engine == "moss-nano"
    assert cfg.tts_voice == "zh-CN-YunxiNeural"
    assert cfg.tts_speed == pytest.approx(1.2)
    assert cfg.tts_pitch == pytest.approx(0.9)


@pytest.fixture()
def isolatedRoots(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_AGENT_WORKSPACES_DIR", str(tmp_path / "wsRoot"))
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    from neurova.agent_config import AgentConfigManager

    manager = AgentConfigManager(config_dir=tmp_path / "agents")
    monkeypatch.setattr("neurova.agent_config.get_config_manager", lambda *a, **k: manager)
    return tmp_path, manager


class _StubAgent:
    def __init__(self, config=None, **kwargs):
        self.config = config


def testAgentConfigFromSavedPreservesAllPersistedFields(tmp_path):
    from neurova.api.app import _agent_config_from_saved

    cfg = _agent_config_from_saved(_allFieldsConfig(), "a1", str(tmp_path / "ws"))
    _assertAllFields(cfg)


def testSavedAgentLoadPreservesAllPersistedFields(isolatedRoots, monkeypatch):
    from neurova.api import app as app_mod
    from neurova.core.agent_workspaces import get_agent_config_path

    tmp_path, _manager = isolatedRoots
    config_path = get_agent_config_path("saved1")
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(_allFieldsConfig(), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("neurova.agent_core.Agent", _StubAgent)

    aid, agent = app_mod._construct_saved_agent("saved1")
    assert aid == "saved1" and agent is not None
    _assertAllFields(agent.config)


def testSavedAgentLoadFallsBackToRegistryForMissingFields(isolatedRoots, monkeypatch):
    from neurova.api import app as app_mod
    from neurova.core.agent_workspaces import get_agent_config_path

    tmp_path, manager = isolatedRoots
    manager.create_agent(
        "reg1", "登记名", "", owner_user_id="42",
        config={
            "model": "m-reg", "provider": "p-reg", "group_id": "g-reg",
            "personality": "登记性格", "constitution": "登记宪法",
        },
    )
    config_path = get_agent_config_path("reg1")
    config_path.parent.mkdir(parents=True, exist_ok=True)
    # 旧格式 workspace 文件：缺 owner/group/personality/constitution
    config_path.write_text(json.dumps({"name": "旧文件", "model": "m-file", "provider": "p-file"}), encoding="utf-8")
    monkeypatch.setattr("neurova.agent_core.Agent", _StubAgent)

    aid, agent = app_mod._construct_saved_agent("reg1")
    assert aid == "reg1" and agent is not None
    cfg = agent.config
    assert cfg.owner_user_id == "42", "workspace 缺 owner 时未回退 agents.json 登记"
    assert cfg.group_id == "g-reg"
    assert cfg.personality == "登记性格"
    assert cfg.constitution == "登记宪法"
    assert cfg.llm_config.model == "m-file", "workspace 已有字段应保持优先"


def testDefaultAgentStartupRestoresPersistedFields(isolatedRoots, monkeypatch):
    from neurova.api import app_state as app_state_mod
    from neurova.api.app_state import AppState, _initialize_components
    from neurova.core.agent_workspaces import get_agent_config_path

    config_path = get_agent_config_path("default")
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(_allFieldsConfig(), ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr("neurova.agent_core.Agent", _StubAgent)
    # 只替换默认 Agent 之后的重量级装配；本测只验证启动默认配置重建。
    monkeypatch.setattr("neurova.llm.provider_manager.get_provider_manager", lambda: None)
    monkeypatch.setattr("neurova.llm.llm_router.LLMRouter", lambda: object())

    class _FakeChannelManager:
        @staticmethod
        def get_instance():
            return object()

    monkeypatch.setattr("neurova.channels.manager.ChannelManager", _FakeChannelManager)
    monkeypatch.setattr("neurova.channels.channel_router.install_channel_router", lambda *a, **k: None)
    monkeypatch.setattr("neurova.admin.admin_service.AdminService", lambda *a, **k: object())
    monkeypatch.setattr("neurova.security.neu_token_manager.NEUTokenManager", lambda *a, **k: object())
    monkeypatch.setattr("neurova.tts.manager.TTSManager", lambda *a, **k: object())
    monkeypatch.setattr("neurova.asr.manager.ASRManager", lambda *a, **k: object())
    monkeypatch.setattr("neurova.api.app._load_saved_agents", lambda state: None)

    state = AppState()
    _initialize_components(state)
    agent = state.agents.get("default")
    assert agent is not None, "默认 Agent 未在启动装配中创建"
    _assertAllFields(agent.config)


def testAgentOwnerAndGroupResolversFallBackToRegistryWhenStateMissing(isolatedRoots, monkeypatch):
    import neurova.api.agent_access as agent_access

    _tmp, manager = isolatedRoots
    manager.create_agent("a1", "A", config={"group_id": "g-reg"}, owner_user_id="42")
    stateAgent = SimpleNamespace(config=SimpleNamespace(owner_user_id=None, group_id=None))
    monkeypatch.setattr(
        "neurova.api.endpoints.get_agent_instance", lambda aid: stateAgent if aid == "a1" else None
    )
    assert agent_access.agentOwnerById("a1") == "42", "运行实例无 owner 时未回退登记面"
    assert agent_access.agentGroupById("a1") == "g-reg", "运行实例无 group_id 时未回退登记面"


def testUpdateAgentSyncsPersonalityConstitutionToRegistry(isolatedRoots, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.auth import get_current_user
    from neurova.api.endpoints import agent as agent_ep
    from neurova.api.endpoints import set_app_state

    _tmp, manager = isolatedRoots
    set_app_state({"agents": {}})
    app = FastAPI()
    app.include_router(agent_ep.router, prefix="/v1/agents")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "u1", "role": "admin", "username": "admin",
    }
    try:
        client = TestClient(app)
        created = client.post(
            "/v1/agents",
            json={"agent_id": "pc9", "name": "PC", "personality": "旧性格", "constitution": "旧宪法"},
        )
        assert created.status_code == 200, created.text

        updated = client.put(
            "/v1/agents/pc9",
            json={"personality": "新性格", "constitution": "新宪法"},
        )
        assert updated.status_code == 200, updated.text

        rec = manager.get_agent("pc9") or {}
        cfg = rec.get("config") or {}
        assert (cfg.get("personality") or rec.get("personality")) == "新性格"
        assert (cfg.get("constitution") or rec.get("constitution")) == "新宪法"
    finally:
        app.dependency_overrides.clear()
        set_app_state(None)
