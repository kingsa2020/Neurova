# -*- coding: utf-8 -*-
"""C6 批一：项目/移动聊天/共享组/Agent 增强/知识导入/工作区文件属主门。

根因（2026-12-17 审计 C6 / F-01/F-02/F-04/F-10/F-12/F-14）：
- projects_api 硬编码 `_DEFAULT_OWNER="default"` 且读写不校验项目 ACL；
- mobile chat:send / agent:switch / context:composition 无 Agent 属主门，
  复用 session_id 不校验会话属主；
- memory_share_groups 整组仅登录门；
- agent_enhancement 四端点无属主门；
- knowledge_ingestion /import /import-url 接受任意 agent_id 无属主门；
- workspace_files 无主/坏配置放行所有登录用户且先 mkdir 后校验。
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("NEUROVA_JWT_SECRET", "test_secret_for_c6_batch1_0123456789abcdef")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_for_c6_batch1_0123456789abcdef")


def _user(uid: str, role: str = "user"):
    return {"user_id": uid, "username": uid, "role": role, "neuser_id": uid}


# ── F-01 projects_api ────────────────────────────────────────────────────


class TestProjectsOwnerGate:
    def testNonOwnerCannotReadUpdateDeleteForeignProject(self, tmp_path, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import projects_api
        from neurova.collaboration.collaboration_isolation import CollaborationIsolationManager
        from tests.auth_headers import overrideIdentity

        manager = CollaborationIsolationManager(data_dir=str(tmp_path / "collab"))
        foreign = manager.create_project(name="bob-private", owner_id="u_bob")
        monkeypatch.setattr(projects_api, "_get_iso_manager", lambda: manager)
        monkeypatch.setattr(projects_api, "_get_scheduler", lambda: None)
        app = FastAPI()
        app.include_router(projects_api.router, prefix="/api/v1/projects")
        overrideIdentity(app, _user("u_alice", "user"))
        client = TestClient(app)

        assert client.get(f"/api/v1/projects/{foreign.project_id}").status_code == 403
        assert client.put(
            f"/api/v1/projects/{foreign.project_id}", json={"name": "hacked"}
        ).status_code == 403
        assert client.delete(f"/api/v1/projects/{foreign.project_id}").status_code == 403
        assert client.get(f"/api/v1/projects/{foreign.project_id}/stats").status_code == 403
        assert client.get(f"/api/v1/projects/{foreign.project_id}/teams").status_code == 403

    def testCreateProjectUsesRequesterAsOwner(self, tmp_path, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import projects_api
        from neurova.collaboration.collaboration_isolation import CollaborationIsolationManager
        from tests.auth_headers import overrideIdentity

        manager = CollaborationIsolationManager(data_dir=str(tmp_path / "collab"))
        monkeypatch.setattr(projects_api, "_get_iso_manager", lambda: manager)
        app = FastAPI()
        app.include_router(projects_api.router, prefix="/api/v1/projects")
        overrideIdentity(app, _user("u_alice", "user"))
        client = TestClient(app)

        resp = client.post("/api/v1/projects", json={"name": "mine"})

        assert resp.status_code == 200, resp.text
        assert resp.json()["owner_id"] == "u_alice", "API 创建的项目仍挂在 default 名下"
        assert manager.get_project(resp.json()["project_id"], user_id="u_alice") is not None


# ── F-02 mobile pairing chat / ws handlers ───────────────────────────────


def _ws():
    ws = MagicMock()
    ws.send_json = AsyncMock()
    return ws


class TestMobilePairingOwnerGate:
    @pytest.fixture()
    def repo(self, monkeypatch):
        repo = MagicMock()
        repo.get_session.return_value = None
        repo.create_session.return_value = "new-session"
        monkeypatch.setattr("neurova.session_repository.get_session_repository", lambda: repo)
        return repo

    @pytest.mark.asyncio
    async def testChatSendRejectsForeignAgentOwner(self, monkeypatch, repo):
        from neurova.api.endpoints import mobile_pairing_chat

        fakeAgent = MagicMock()
        fakeAgent.chat = AsyncMock(return_value={"text": "hi", "success": True})
        monkeypatch.setattr("neurova.core.agent_workspaces.agent_exists", lambda aid: True)
        monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda aid="": fakeAgent)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        ws = _ws()

        await mobile_pairing_chat._handle_chat_send(
            ws, {"type": "chat:send", "content": "hi", "agent_id": "victim"}, "u_attacker"
        )

        sent = ws.send_json.call_args.args[0]
        assert sent["type"] == "error" and sent.get("code") == "agent_forbidden", sent
        assert fakeAgent.chat.await_count == 0
        assert repo.create_session.call_count == 0

    @pytest.mark.asyncio
    async def testChatSendRejectsForeignSessionReuse(self, monkeypatch, repo):
        from neurova.api.endpoints import mobile_pairing_chat

        repo.get_session.return_value = {"session_id": "s1", "user_id": "u_owner", "agent_id": "a1"}
        fakeAgent = MagicMock()
        fakeAgent.chat = AsyncMock(return_value={"text": "hi", "success": True})
        monkeypatch.setattr("neurova.core.agent_workspaces.agent_exists", lambda aid: True)
        monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda aid="": fakeAgent)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_attacker")
        ws = _ws()

        await mobile_pairing_chat._handle_chat_send(
            ws,
            {"type": "chat:send", "content": "hi", "agent_id": "a1", "session_id": "s1"},
            "u_attacker",
        )

        sent = ws.send_json.call_args.args[0]
        assert sent["type"] == "error" and sent.get("code") == "session_forbidden", sent
        assert fakeAgent.chat.await_count == 0

    @pytest.mark.asyncio
    async def testAgentSwitchRejectsForeignAgent(self, monkeypatch):
        from neurova.api.endpoints import mobile_pairing_ws_handlers as wsHandlers

        fakeAgent = SimpleNamespace(agent_id="victim", name="Victim")
        monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda aid="": fakeAgent)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        ws = _ws()

        await wsHandlers._handle_agent_switch(
            ws, {"type": "agent:switch", "agent_id": "victim"}, "u_attacker"
        )

        sent = ws.send_json.call_args.args[0]
        assert sent["type"] == "error" and sent.get("code") == "agent_forbidden", sent

    @pytest.mark.asyncio
    async def testContextCompositionRejectsForeignAgent(self, monkeypatch):
        from neurova.api.endpoints import mobile_pairing_ws_handlers as wsHandlers

        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        ws = _ws()

        await wsHandlers._handle_context_composition(
            ws, {"agent_id": "victim", "session_id": ""}, "u_attacker"
        )

        sent = ws.send_json.call_args.args[0]
        assert sent["type"] == "error" and sent.get("code") == "agent_forbidden", sent


# ── F-04 memory_share_groups ────────────────────────────────────────────


class TestMemoryShareGroupsAdminGate:
    def testNonAdminCannotCreateOrListGroups(self, tmp_path, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import memory_share_groups as MSG
        from neurova.cognitive_layers.memory_layer import share_group as SG
        from tests.auth_headers import overrideIdentity

        monkeypatch.setattr(MSG, "_STORE_PATH", str(tmp_path / "groups.json"))
        SG.reset_share_group_manager()
        app = FastAPI()
        app.include_router(MSG.router, prefix="/api/v1")
        overrideIdentity(app, _user("u1", "user"))
        client = TestClient(app)

        resp = client.post("/api/v1/memory-share-groups", json={"name": "g", "agent_ids": ["a1"]})
        assert resp.status_code == 403, resp.text
        assert client.get("/api/v1/memory-share-groups").status_code == 403
        SG.reset_share_group_manager()


# ── F-12 agent_enhancement ──────────────────────────────────────────────


class TestAgentEnhancementOwnerGate:
    def testForeignStatusAndRestartRejected(self, tmp_path, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import agent_enhancement
        from tests.auth_headers import overrideIdentity

        fakeAgent = MagicMock()
        monkeypatch.setattr(agent_enhancement, "_get_agent", lambda aid: fakeAgent)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        app = FastAPI()
        app.include_router(agent_enhancement.router, prefix="/api/v1/agents")
        overrideIdentity(app, _user("u_attacker", "user"))
        client = TestClient(app)

        assert client.get("/api/v1/agents/victim/status").status_code == 403
        assert client.get("/api/v1/agents/victim/capabilities").status_code == 403
        assert client.post("/api/v1/agents/victim/restart").status_code == 403


# ── F-14 knowledge_ingestion ────────────────────────────────────────────


class TestKnowledgeIngestionOwnerGate:
    def testImportFileRejectsForeignAgent(self, monkeypatch):
        from fastapi import HTTPException

        from neurova.api.endpoints import knowledge_ingestion as kb

        upload = MagicMock()
        upload.filename = "x.txt"
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        called = []
        monkeypatch.setattr(kb, "_import_file_data", lambda *a, **k: called.append(a) or ([], "no"))

        with pytest.raises(HTTPException) as raised:
            asyncio.run(kb.import_knowledge_file(
                upload, request=None, current_user=_user("u_attacker"),
                agent_id="victim", sync=True,
            ))
        assert raised.value.status_code == 403
        assert called == []

    def testImportUrlRejectsForeignAgent(self, monkeypatch):
        from fastapi import HTTPException

        from neurova.api.endpoints import knowledge_ingestion as kb

        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        called = []
        monkeypatch.setattr(kb, "_fetch_url", lambda url: called.append(url) or b"")
        with pytest.raises(HTTPException) as raised:
            asyncio.run(kb.import_knowledge_url(
                request=None, current_user=_user("u_attacker"),
                agent_id="victim", url="https://example.com/a", sync=True,
            ))
        assert raised.value.status_code == 403
        assert called == []


# ── F-10 workspace_files ────────────────────────────────────────────────


class TestWorkspaceFilesOwnerGate:
    def testNoOwnerOnlyAdminAllowed(self, monkeypatch, tmp_path):
        from fastapi import HTTPException

        from neurova.api.endpoints import workspace_files
        from neurova.core import agent_workspaces as aw

        monkeypatch.setattr(aw, "agent_exists", lambda aid: True)
        monkeypatch.setattr(workspace_files, "get_agent_workspace_dir", lambda aid: tmp_path / aid / "workspaces")
        monkeypatch.setattr(workspace_files, "get_agent_config_path", lambda aid: tmp_path / aid / "agent_config.json", raising=False)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: None)

        with pytest.raises(HTTPException) as raised:
            workspace_files._workspace_root("legacy-agent", _user("u1", "user"))
        assert raised.value.status_code == 403
        assert not (tmp_path / "legacy-agent").exists(), "403 前仍建出了工作区目录"

        root = workspace_files._workspace_root("legacy-agent", _user("u_admin", "admin"))
        assert root == (tmp_path / "legacy-agent" / "workspaces").resolve()

    def testOtherOwnerRejectedAndNoMkdir(self, monkeypatch, tmp_path):
        from fastapi import HTTPException

        from neurova.api.endpoints import workspace_files
        from neurova.core import agent_workspaces as aw

        monkeypatch.setattr(aw, "agent_exists", lambda aid: True)
        monkeypatch.setattr(workspace_files, "get_agent_workspace_dir", lambda aid: tmp_path / aid / "workspaces")
        monkeypatch.setattr(workspace_files, "get_agent_config_path", lambda aid: tmp_path / aid / "agent_config.json", raising=False)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")

        with pytest.raises(HTTPException) as raised:
            workspace_files._workspace_root("a1", _user("u_attacker", "user"))
        assert raised.value.status_code == 403
        assert not (tmp_path / "a1").exists()

        root = workspace_files._workspace_root("a1", _user("u_owner", "user"))
        assert root.is_dir()
