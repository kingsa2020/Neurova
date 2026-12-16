# -*- coding: utf-8 -*-
"""M-07：fail-open（get_current_user_or_default）端点收严登录/属主门。

审计盘点 34 个默认身份回落端点的剩余面：negative_screen_settings（4）、
neurflow_stores（8）、notifications（9）、knowledge_graph_api（4 GET）、stats（2）。
写面与用户私有配置/通知/店铺必须严格登录；图谱 GET 还须 agent 属主门
（避免任意登录用户读默认租户内任意 agent 图谱）；stats 读面同收登录门。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.auth_headers import bearerHeaders


# ── negative_screen_settings ───────────────────────────────────────────


class TestNegativeScreenStrictAuth:
    @pytest.fixture
    def app(self, tmp_path, monkeypatch):
        from neurova.api.endpoints import negative_screen_settings as ns_ep
        from neurova.notifications.negative_screen import NegativeScreenConfigManager

        manager = NegativeScreenConfigManager(data_dir=str(tmp_path / "negative_screen"))
        app = FastAPI()
        app.include_router(ns_ep.router, prefix="/api/v1/negative-screen")
        app.dependency_overrides[ns_ep._get_config_manager] = lambda: manager
        return app

    def testAnonymousRejected401(self, app):
        c = TestClient(app)
        assert c.get("/api/v1/negative-screen").status_code == 401
        assert c.put("/api/v1/negative-screen", json={"enabled": True}).status_code == 401
        assert c.post("/api/v1/negative-screen/test", json={}).status_code == 401
        assert c.delete("/api/v1/negative-screen").status_code == 401

    def testAuthenticatedAllowed(self, app):
        c = TestClient(app, headers=bearerHeaders("u1"))
        assert c.get("/api/v1/negative-screen").status_code == 200
        assert c.put("/api/v1/negative-screen", json={"auth_code": "k"}).status_code == 200
        assert c.delete("/api/v1/negative-screen").status_code == 200


# ── notifications ──────────────────────────────────────────────────────


class TestNotificationsStrictAuth:
    @pytest.fixture
    def app(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NEUROVA_NOTIFICATIONS_PATH", str(tmp_path / "notifications.json"))
        from neurova.api.endpoints import notifications as notif
        from neurova.notifications import manager as mem

        mem.reset_notification_manager()
        app = FastAPI()
        app.include_router(notif.router, prefix="/api/v1/notifications")
        yield app
        mem.reset_notification_manager()

    def testAnonymousRejected401(self, app):
        c = TestClient(app)
        assert c.get("/api/v1/notifications").status_code == 401
        assert c.get("/api/v1/notifications/unread-count").status_code == 401
        assert c.post("/api/v1/notifications/mark-all-read").status_code == 401
        assert c.delete("/api/v1/notifications/n-1").status_code == 401

    def testAuthenticatedReadsOwnBucket(self, app):
        c = TestClient(app, headers=bearerHeaders("u1"))
        body = c.get("/api/v1/notifications")
        assert body.status_code == 200 and body.json()["data"]["total"] == 0
        assert c.get("/api/v1/notifications/unread-count").status_code == 200


# ── neurflow_stores ────────────────────────────────────────────────────


class TestNeurflowStoresStrictAuth:
    @pytest.fixture
    def app(self, tmp_path, monkeypatch):
        from neurova.api.endpoints import neurflow_api
        from neurova.collaboration.neurflow.storage import NeurflowStorage
        from neurova.collaboration.neurflow.store_connections import StoreConnectionManager
        from neurova.llm.providers.secret_store_clean import SecretStore

        storage = NeurflowStorage(str(tmp_path / "nf.db"))
        secret = SecretStore(master_key="m07-test-key", storage_path=str(tmp_path / "secrets.json"))
        manager = StoreConnectionManager(storage=storage, secret_store=secret)
        monkeypatch.setattr(neurflow_api, "_get_store_manager", lambda: manager)
        from neurova.api.endpoints import neurflow_stores

        app = FastAPI()
        app.include_router(neurflow_stores.router, prefix="/api/v1/neurflow")
        yield app
        storage.close()

    def testAnonymousRejected401(self, app):
        c = TestClient(app)
        assert c.get("/api/v1/neurflow/stores").status_code == 401
        assert c.post("/api/v1/neurflow/stores", json={
            "platform": "taobao", "store_name": "x"
        }).status_code == 401
        assert c.put("/api/v1/neurflow/stores/s1", json={"store_name": "y"}).status_code == 401
        assert c.delete("/api/v1/neurflow/stores/s1").status_code == 401

    def testAuthenticatedCanListOwnStores(self, app):
        c = TestClient(app, headers=bearerHeaders("u1"))
        r = c.get("/api/v1/neurflow/stores")
        assert r.status_code == 200 and r.json()["total"] == 0


# ── knowledge_graph_api 4 GET ──────────────────────────────────────────


class TestKnowledgeGraphOwnershipGate:
    @pytest.fixture
    def ctx(self, monkeypatch):
        from neurova.api.endpoints import knowledge_graph_api as kg
        from neurova.cognitive_layers.knowledge_graph.manager import (
            KnowledgeGraphManager,
            NodeType,
        )

        mgr = KnowledgeGraphManager(auto_save=False)
        node = mgr.add_node(label="OrderEntity", node_type=NodeType.CONCEPT)
        monkeypatch.setattr(kg, "_get_kg_manager", lambda agent_id="default", tenant_id="default": mgr)
        monkeypatch.setattr(
            "neurova.api.agent_access.agentOwnerById",
            lambda agentId: "owner-1" if agentId == "victim" else None,
        )
        monkeypatch.setattr(
            "neurova.api.endpoints.knowledge_common.get_repository",
            lambda: type("R", (), {"visible_items": lambda self, *a, **k: []})(),
        )
        app = FastAPI()
        app.include_router(kg.router, prefix="/api/v1/knowledge-graph")
        return app, node.node_id

    def _urls(self, node_id):
        return [
            "/api/v1/knowledge-graph/victim/knowledge-graph",
            "/api/v1/knowledge-graph/victim/spatial-nodes",
            "/api/v1/knowledge-graph/victim/knowledge-graph/search?q=Order",
            f"/api/v1/knowledge-graph/victim/knowledge-graph/nodes/{node_id}",
        ]

    def testAnonymousRejected401(self, ctx):
        app, node_id = ctx
        c = TestClient(app)
        for url in self._urls(node_id):
            assert c.get(url).status_code == 401, url

    def testNonOwnerRejected403(self, ctx):
        app, node_id = ctx
        c = TestClient(app, headers=bearerHeaders("intruder"))
        for url in self._urls(node_id):
            assert c.get(url).status_code == 403, url

    def testOwnerAllowed200(self, ctx):
        app, node_id = ctx
        c = TestClient(app, headers=bearerHeaders("owner-1"))
        for url in self._urls(node_id):
            assert c.get(url).status_code == 200, url


# ── stats 2 read faces ─────────────────────────────────────────────────


class TestStatsStrictAuth:
    @pytest.fixture
    def app(self, monkeypatch):
        from neurova.api.endpoints import stats

        monkeypatch.setattr(stats, "_agentStatsRows", lambda callerId: [])
        monkeypatch.setattr(stats, "_build_overview", lambda: {})
        monkeypatch.setattr(stats, "_build_trends", lambda days=7: [])
        app = FastAPI()
        app.include_router(stats.router, prefix="/api/v1/stats")
        return app

    def testAnonymousRejected401(self, app):
        c = TestClient(app)
        assert c.get("/api/v1/stats/agents").status_code == 401
        assert c.get("/api/v1/stats/export").status_code == 401

    def testAuthenticatedAllowed200(self, app):
        c = TestClient(app, headers=bearerHeaders("u1"))
        assert c.get("/api/v1/stats/agents").status_code == 200
        assert c.get("/api/v1/stats/export").status_code == 200
