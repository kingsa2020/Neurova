# -*- coding: utf-8 -*-
"""C6 批二：协作房间读/人格宪法/growth/knowledge_graph/本体推理/trace 属主门。"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("NEUROVA_JWT_SECRET", "test_secret_for_c6_batch2_0123456789abcdef")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_for_c6_batch2_0123456789abcdef")


def _user(uid, role="user"):
    return {"user_id": uid, "username": uid, "role": role, "neuser_id": uid, "tenant_id": "default"}


class TestCollaborationRoomReadsMemberOnly:
    def testNonMemberCannotReadRoomOrMessages(self, monkeypatch):
        from fastapi import HTTPException

        from neurova.api.endpoints import collaboration_room_api as ra

        project = SimpleNamespace(
            project_id="room1", owner_id="u_owner", name="R", description="",
            members={"u_owner": SimpleNamespace(role="owner")}, metadata={},
        )
        fakeManager = SimpleNamespace(get_project=lambda pid: project if pid == "room1" else None)
        monkeypatch.setattr(ra, "get_collaboration_manager", lambda: fakeManager)
        monkeypatch.setattr(ra, "get_room_store", lambda: MagicMock())

        with pytest.raises(HTTPException) as e1:
            asyncio.run(ra.get_room("room1", current_user=_user("stranger")))
        assert e1.value.status_code == 403
        with pytest.raises(HTTPException) as e2:
            asyncio.run(ra.get_room_messages("room1", limit=10, current_user=_user("stranger")))
        assert e2.value.status_code == 403


class TestPersonalityConstitutionOwnerGate:
    def testForeignUserRejected(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import growth as growthApi
        from tests.auth_headers import overrideIdentity

        monkeypatch.setattr(growthApi, "_get_agent", lambda agent_id="": SimpleNamespace(
            config=SimpleNamespace(owner_user_id="u_owner"), personality="", constitution=""))
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        app = FastAPI()
        app.include_router(growthApi.router, prefix="/api/v1/growth")
        overrideIdentity(app, _user("u_attacker"))
        c = TestClient(app)

        assert c.get("/api/v1/growth/personality", params={"agent_id": "victim"}).status_code == 403
        assert c.put("/api/v1/growth/personality", params={"agent_id": "victim"},
                     json={"traits": {}}).status_code == 403
        assert c.get("/api/v1/growth/constitution", params={"agent_id": "victim"}).status_code == 403
        assert c.get("/api/v1/growth/capabilities", params={"agent_id": "victim"}).status_code == 403
        assert c.get("/api/v1/growth/reflection", params={"agent_id": "victim"}).status_code == 403
        assert c.get("/api/v1/growth/motivation", params={"agent_id": "victim"}).status_code == 403


class TestKnowledgeGraphOwnerGate:
    def testSubgraphRejectsForeignAgent(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import knowledge_graph_api as kg

        class FakeManager:
            def get_subgraph(self, **kwargs):
                return {"nodes": [], "edges": []}

            def get_stats(self):
                return SimpleNamespace(to_dict=lambda: {"node_count": 0, "edge_count": 0})

        monkeypatch.setattr(kg, "_get_kg_manager", lambda agent_id, tenant: FakeManager())
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        app = FastAPI()
        app.include_router(kg.router, prefix="/api/v1/knowledge-graph")
        from neurova.api import auth as authMod
        app.dependency_overrides[authMod.get_current_user_or_service] = lambda: _user("u_attacker")
        c = TestClient(app)

        assert c.get("/api/v1/knowledge-graph/victim/subgraph").status_code == 403
        assert c.get("/api/v1/knowledge-graph/victim/studio").status_code == 403
        assert c.get("/api/v1/knowledge-graph/victim/knowledge-graph/authority-drift").status_code == 403
        assert c.post("/api/v1/knowledge-graph/victim/knowledge-graph/projection/rebuild").status_code == 403


class TestOntologyReasoningOwnerGate:
    def testForeignAgentRejected(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import knowledge_ontology_reasoning as kor
        from neurova.api import auth as authMod

        monkeypatch.setattr(kor, "_ontologyParts", lambda: (MagicMock(), MagicMock(), MagicMock()))
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        from neurova.knowledge.ontology import graph_analytics
        monkeypatch.setattr(graph_analytics, "kHopNeighbors", lambda *a, **k: {})
        app = FastAPI()
        app.include_router(kor.router, prefix="/v1/knowledge")
        app.dependency_overrides[authMod.get_current_user_or_service] = lambda: _user("u_attacker")
        c = TestClient(app)

        r = c.get("/v1/knowledge/ontology/graph/neighbors",
                  params={"subject": "x", "agent_id": "victim"})
        assert r.status_code == 403, r.text


class TestTraceOwnerGate:
    def testListFilteredAndDetailHiddenForForeignTrace(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import trace as traceApi
        from neurova.api import auth as authMod

        class FakeTrace:
            user_id = "u_owner"
            agent_id = "a1"

            def to_dict(self):
                return {"trace_id": "t1", "session_id": "s1", "agent_id": "a1",
                        "user_id": "u_owner", "spans": {}, "stats": {}, "start_time": "x",
                        "total_duration_ms": 1.0}

        class FakeRecorder:
            def list_traces(self, **kwargs):
                return [{"trace_id": "t1", "agent_id": "a1", "user_id": "u_owner",
                         "session_id": "s1", "created_at": "x", "duration_ms": 1.0, "stats": {}}]

            def load_trace(self, trace_id):
                return FakeTrace() if trace_id == "t1" else None

        monkeypatch.setattr(traceApi, "_recorder", lambda: FakeRecorder())
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: "u_owner")
        from tests.auth_headers import overrideIdentity

        app = FastAPI()
        app.include_router(traceApi.router, prefix="/api/v1/trace")
        overrideIdentity(app, _user("u_attacker"))
        c = TestClient(app)

        listed = c.get("/api/v1/trace", params={"agent_id": "a1"})
        assert listed.status_code == 200
        assert listed.json() == [], f"foreign trace leaked in list: {listed.json()}"
        detail = c.get("/api/v1/trace/t1")
        assert detail.status_code in (403, 404), detail.text
        export = c.get("/api/v1/trace/t1/export")
        assert export.status_code in (403, 404), export.text
