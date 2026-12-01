# -*- coding: utf-8 -*-
"""W2：实体归一化与依赖图作用域隔离。

钉死三件事：
1. entities/edges 落作用域列与复合索引，旧库可迁移；
2. 同作用域别名/共现可归一，显式 label 与证据冲突不过合并；
3. 候选召回、边端点、API/recall 读面均不得跨 agent/租户/用户/chat_scope。
"""
from __future__ import annotations

import sqlite3

import pytest

from neurova.cognitive_layers.memory_layer.dependency_graph import (
    DependencyEdge,
    DependencyGraph,
    DependencyType,
    EntityNode,
    get_dependency_graph,
    reset_dependency_graph,
)


SCOPE_A = ("agent-a", "tenant-a", "user-a", "direct")
SCOPE_B = ("agent-b", "tenant-a", "user-a", "direct")
SCOPE_TENANT_B = ("agent-a", "tenant-b", "user-a", "direct")
SCOPE_ROOM = ("agent-a", "tenant-a", "user-a", "room:r1")


@pytest.fixture(autouse=True)
def _clean_graph():
    reset_dependency_graph()
    yield
    reset_dependency_graph()


def _entity(entity_id, name, scope=SCOPE_A, *, entity_type="person", **metadata):
    return EntityNode(
        id=entity_id,
        name=name,
        entity_type=entity_type,
        agent_id=scope[0],
        neuser_id=scope[1],
        user_id=scope[2],
        chat_scope=scope[3],
        metadata=metadata,
    )


def test_scoped_schema_migrates_legacy_graph(tmp_path):
    db_path = tmp_path / "legacy-graph.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE entities (id TEXT PRIMARY KEY, name TEXT NOT NULL,"
        " entity_type TEXT NOT NULL, metadata TEXT DEFAULT '{}',"
        " created_at REAL, updated_at REAL)"
    )
    conn.execute(
        "CREATE TABLE edges (id TEXT PRIMARY KEY, source_id TEXT NOT NULL,"
        " target_id TEXT NOT NULL, dep_type TEXT NOT NULL, confidence REAL,"
        " evidence TEXT, metadata TEXT, created_at REAL)"
    )
    conn.commit()
    conn.close()

    graph = DependencyGraph(str(db_path))
    conn = sqlite3.connect(db_path)
    try:
        for table in ("entities", "edges"):
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            assert {"agent_id", "neuser_id", "user_id", "chat_scope"} <= columns
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(entities)")}
        assert "idx_entities_scope_name" in indexes
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 1
    finally:
        conn.close()
    assert graph.entities == {}


def test_alias_and_cooccurrence_merge_without_overmerge():
    graph = DependencyGraph()
    assert graph.add_entity(_entity("p1", "张三", memory_id="m1", person_id="p1"))
    assert graph.add_entity(_entity("p2", "小张", memory_id="m1", person_id="p1"))
    assert graph.add_entity(_entity("p3", "张三丰", memory_id="m2", person_id="p3"))

    assert "p2" not in graph.entities
    canonical = graph.get_entity("p1", scope=SCOPE_A)
    assert canonical is not None
    assert "小张" in canonical.metadata["aliases"]
    assert graph.get_entity("p3", scope=SCOPE_A) is not None


def test_shared_evidence_and_time_do_not_merge_different_people():
    from neurova.cognitive_layers.memory_layer.entity_normalization import (
        MERGE_THRESHOLD,
        normalizationScore,
    )

    graph = DependencyGraph()
    graph.add_entity(_entity("li", "李雷", memory_id="m1", created_at=1_000_000.0))
    graph.add_entity(_entity("han", "韩雷", memory_id="m1", created_at=1_000_000.0))

    incoming = _entity("han", "韩雷", memory_id="m1", created_at=1_000_000.0)
    existing = graph.get_entity("li", scope=SCOPE_A)
    assert normalizationScore(incoming, existing) < MERGE_THRESHOLD
    assert {"li", "han"} <= set(graph.entities)


def test_explicit_label_never_fuzzy_merges():
    graph = DependencyGraph()
    assert graph.add_entity(_entity("l1", "Release", entity_type="label", memory_id="m1"))
    assert graph.add_entity(_entity("l2", "Release Candidate", entity_type="label", memory_id="m1"))
    assert {"l1", "l2"} <= set(graph.entities)


def test_same_name_never_merges_across_scope_buckets():
    graph = DependencyGraph()
    for entity_id, scope in (("a", SCOPE_A), ("b", SCOPE_B),
                             ("t", SCOPE_TENANT_B), ("r", SCOPE_ROOM)):
        assert graph.add_entity(_entity(entity_id, "张三", scope, memory_id=entity_id))

    assert len(graph.entitiesInScope(SCOPE_A)) == 1
    assert len(graph.entitiesInScope(SCOPE_B)) == 1
    assert len(graph.entitiesInScope(SCOPE_TENANT_B)) == 1
    assert len(graph.entitiesInScope(SCOPE_ROOM)) == 1
    assert graph.get_entity("a", scope=SCOPE_B) is None
    assert graph.get_downstream("a", scope=SCOPE_B) == []


def test_alias_merge_rewrites_edge_endpoints_and_rejects_cross_scope_edge():
    graph = DependencyGraph()
    graph.add_entity(_entity("p1", "张三", memory_id="m1"))
    graph.add_entity(_entity("p2", "小张", memory_id="m1"))
    graph.add_entity(_entity("org", "Acme", entity_type="organization", memory_id="m1"))
    edge = DependencyEdge(
        id="works", source_id="p2", target_id="org",
        dep_type=DependencyType.SUPPORT,
        agent_id=SCOPE_A[0], neuser_id=SCOPE_A[1],
        user_id=SCOPE_A[2], chat_scope=SCOPE_A[3],
    )
    assert graph.add_dependency(edge) is True
    assert edge.source_id == "p1"
    assert graph.get_downstream("p1", scope=SCOPE_A) == ["org"]

    graph.add_entity(_entity("other", "Other", SCOPE_B))
    assert graph.add_dependency(DependencyEdge(
        id="cross", source_id="p1", target_id="other",
        dep_type=DependencyType.SUPPORT,
        agent_id=SCOPE_A[0], neuser_id=SCOPE_A[1],
        user_id=SCOPE_A[2], chat_scope=SCOPE_A[3],
    )) is False


def test_moe_extractor_writes_scoped_singleton(monkeypatch):
    from neurova.cognitive_layers.memory_layer.moe_dependency_extractor import (
        MOEDependencyExtractor,
    )

    graph = get_dependency_graph()
    extractor = MOEDependencyExtractor(dependency_graph=graph)
    import asyncio

    deps = asyncio.run(extractor.extract_from_memory(
        memory_id="m1",
        content="张三 依赖 数据库，小张 需要 API 接口",
        metadata={"chat_scope": "direct"},
        scope=SCOPE_A,
    ))
    assert deps
    assert graph.entitiesInScope(SCOPE_A)
    assert all(node.agent_id == SCOPE_A[0] for node in graph.entitiesInScope(SCOPE_A))
    assert graph.entitiesInScope(SCOPE_B) == []


def test_manager_background_extraction_captures_request_scope():
    from types import SimpleNamespace
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    class ImmediateExecutor:
        def submit(self, fn):
            fn()

    graph = get_dependency_graph()
    manager = MemoryManager.__new__(MemoryManager)
    manager._agent_id = SCOPE_A[0]
    manager._neuser_id = SCOPE_A[1]
    manager._user_id = SCOPE_A[2]
    manager._dependency_executor = ImmediateExecutor()
    manager._extract_dependency_async(
        "m-room", "张三 依赖 数据库",
        {"turn_origin": "collaboration", "session_id": "project_r1"},
    )
    assert graph.entitiesInScope((*SCOPE_A[:3], "room:project_r1"))
    assert graph.entitiesInScope(SCOPE_A) == []


def test_graph_recall_channel_rejects_other_scope_memories():
    from types import SimpleNamespace
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine
    from neurova.cognitive_layers.memory_layer.cascade_engine import CascadeEngine
    from neurova.cognitive_layers.memory_layer.absence_reasoner import AbsenceReasoner
    from neurova.cognitive_layers.memory_layer.moe_dependency_extractor import MOEDependencyExtractor

    graph = get_dependency_graph()
    for entity_id, scope, memory_id in (("a", SCOPE_A, "m-a"), ("b", SCOPE_B, "m-b")):
        graph.add_entity(_entity(entity_id, "张三", scope, memory_id=memory_id))
        graph.add_entity(_entity(f"{entity_id}-db", "数据库", scope, memory_id=f"{memory_id}-db"))
        graph.add_dependency(DependencyEdge(
            id=f"edge-{entity_id}", source_id=entity_id, target_id=f"{entity_id}-db",
            dep_type=DependencyType.PREREQUISITE,
            agent_id=scope[0], neuser_id=scope[1], user_id=scope[2], chat_scope=scope[3],
        ))
    engine = NeurovaRecallEngine.__new__(NeurovaRecallEngine)
    engine.memory_manager = SimpleNamespace(_agent_id=SCOPE_A[0], memoryScope=lambda: SCOPE_A[1:3])
    engine._dependency_graph = graph
    engine._dependency_extractor = MOEDependencyExtractor(dependency_graph=graph)
    engine._cascade_engine = CascadeEngine(graph)
    engine._absence_reasoner = AbsenceReasoner(graph)
    engine._neuron_initialized = True

    recalled = engine._channel_graph("张三", 10, scope=SCOPE_A)
    assert {item.memory_id for item in recalled} == {"m-a-db"}


def test_neuron_create_alias_returns_canonical_entity_id(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from neurova.api import auth as authModule
    from neurova.api.endpoints import neuron as neuronModule
    from neurova.cognitive_layers.memory_layer.dependency_graph import DependencyGraph

    graph = DependencyGraph(db_path=str(tmp_path / "graph.db"))
    monkeypatch.setattr(neuronModule, "get_shared_graph", lambda: graph)
    monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "user-a")
    app = FastAPI()
    app.include_router(neuronModule.router, prefix="/api")
    app.dependency_overrides[authModule.get_current_user] = lambda: {
        "neuser_id": "tenant-a", "user_id": "user-a",
    }
    with TestClient(app) as client:
        first = client.post("/api/neuron/entities", json={
            "name": "张三", "entity_type": "person",
            "metadata": {"occurred_at": "2026-11-30", "memory_id": "m-1"},
        })
        alias = client.post("/api/neuron/entities", json={
            "name": "小张", "entity_type": "person",
            "metadata": {"occurred_at": "2026-11-30", "memory_id": "m-1"},
        })
        assert first.status_code == alias.status_code == 200
        assert alias.json()["data"]["id"] == first.json()["data"]["id"]
        assert client.get("/api/neuron/entities").json()["total"] == 1


def test_neuron_http_reads_are_isolated_by_authenticated_owner(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from neurova.api import auth as authModule
    from neurova.api.endpoints import neuron as neuronModule

    monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "user-a")
    app = FastAPI()
    app.include_router(neuronModule.router, prefix="/api")
    current = {"neuser_id": "tenant-a", "user_id": "user-a"}
    app.dependency_overrides[authModule.get_current_user] = lambda: dict(current)
    with TestClient(app) as client:
        created = client.post("/api/neuron/entities", json={"name": "私有实体", "entity_type": "object"})
        assert created.status_code == 200, created.text
        assert client.get("/api/neuron/entities").json()["total"] == 1
        current["user_id"] = "user-b"
        assert client.get("/api/neuron/entities").json()["total"] == 0
        assert client.get("/api/neuron/stats").json()["data"]["total_entities"] == 0
