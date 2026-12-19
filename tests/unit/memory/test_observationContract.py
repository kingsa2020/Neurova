# -*- coding: utf-8 -*-
"""HS-05 观察态统一契约与版本历史（升级计划 reference_ag 超越 波 1 首卡）。

钉住的契约：
- 写面契约单源 ``observation_contract``：evidence 必填且非空（空/空白拒写，
  显式 ``ObservationContractError``）；``proofCount``/``basedOn``/``refinedAt``/
  ``contractVersion`` 归一落 metadata；旧键（``evidence``/``induced_at``/
  ``refined_at``/``member_schemas``）读面兼容归一；
- 归纳写入点（schema 创建 / core schema 新建与 refine）都过契约，产物 metadata
  带 contractVersion，历史/证据/成员语义不回归；
- 写面 ``recordConsolidatedObservation`` 复用既有 ``memory_versions`` 落版本
  快照（不新建历史表），``getObservationHistory`` 按作用域读历史；
- 读面 ``GET /api/v1/memory/{id}/observation`` 返回契约视图 + 版本摘要，
  跨作用域不可见（404）。
"""
from __future__ import annotations

import types

import pytest

from neurova.cognitive_layers.memory_layer.dependency_graph import (
    DependencyGraph,
    EntityNode,
    get_dependency_graph,
    reset_dependency_graph,
)
from neurova.cognitive_layers.memory_layer.version_control import MemoryVersionControl
from tests.auth_headers import bearerHeaders


class _FakeManager:
    """只提供 get_all_memories 的桩（与 test_sleep_induction 同口径）。"""

    def __init__(self, rows):
        self._rows = rows

    def get_all_memories(self, scoped=False):
        return list(self._rows)


def _row(rid, content, embedding, scope=("a1", "n1", "u1")):
    agent_id, neuser_id, user_id = scope
    return {
        "id": rid,
        "content": content,
        "embedding": embedding,
        "lifecycle_stage": "active",
        "memory_type": "semantic",
        "category": "general",
        "agent_id": agent_id,
        "neuser_id": neuser_id,
        "user_id": user_id,
        "temperature": 50.0,
    }


def _observation(
    obs_id="core_schema:agentA:1",
    scope=("agentA", "alice", "alice", "direct"),
    pattern="发布日固定为周五",
):
    agent_id, neuser_id, user_id, chat_scope = scope
    return EntityNode(
        id=obs_id,
        name="发布节奏",
        entity_type="core_schema",
        agent_id=agent_id,
        neuser_id=neuser_id,
        user_id=user_id,
        chat_scope=chat_scope,
        metadata={
            "pattern": pattern,
            "evidence": ["mem-1"],
            "scope": [agent_id, neuser_id, user_id],
            "induced_at": "2026-12-20T00:00:00+00:00",
            "name": "发布节奏",
        },
    )


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    from neurova.cognitive_layers.memory_layer.version_control import reset_all_version_control

    reset_dependency_graph()
    reset_all_version_control()
    monkeypatch.delenv("NEUROVA_SLEEP_INDUCTION", raising=False)
    yield
    reset_dependency_graph()
    reset_all_version_control()


# ────────────────────────────────────────────────────────────
# 契约单源
# ────────────────────────────────────────────────────────────


def test_contractMetadataStampsFieldsAndNormalizesLegacyEvidence():
    """写面契约：去重/滤空、proofCount、basedOn、refinedAt、contractVersion 一次盖齐。"""
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        OBSERVATION_CONTRACT_VERSION,
        contractObservationMetadata,
    )

    meta = contractObservationMetadata({
        "pattern": "p",
        "evidence": ["m1", "m2", "m1", ""],
        "scope": ["a", "n", "u"],
        "induced_at": "2026-12-20T00:00:00+00:00",
    })
    assert meta["contractVersion"] == OBSERVATION_CONTRACT_VERSION
    assert meta["evidence"] == ["m1", "m2"]
    assert meta["proofCount"] == 2
    assert meta["basedOn"] == ["m1", "m2"]
    assert meta["refinedAt"] == "2026-12-20T00:00:00+00:00"


def test_contractRejectsEvidenceLessObservation():
    """缺 evidence / 空 evidence / 类型非法 → 显式 ObservationContractError（拒写）。"""
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        ObservationContractError,
        contractObservationMetadata,
    )

    with pytest.raises(ObservationContractError):
        contractObservationMetadata({"pattern": "x", "scope": ["a", "n", "u"]})
    with pytest.raises(ObservationContractError):
        contractObservationMetadata({"pattern": "x", "scope": ["a", "n", "u"], "evidence": []})
    with pytest.raises(ObservationContractError):
        contractObservationMetadata({
            "pattern": "x", "scope": ["a", "n", "u"], "evidence": ["m1"], "proofCount": "bad",
        })


def test_observationViewReadsLegacyMetadata():
    """旧 metadata（无 contractVersion / 旧键名）读面归一，非观察实体返回 None。"""
    from neurova.cognitive_layers.memory_layer.observation_contract import observationView

    entity = EntityNode(
        id="schema:legacy:1",
        name="旧产物",
        entity_type="schema",
        metadata={
            "pattern": "p",
            "evidence": ["m1"],
            "scope": ["a", "n", "u"],
            "induced_at": "2026-12-19T00:00:00+00:00",
        },
    )
    view = observationView(entity)
    assert view is not None
    assert view["evidenceIds"] == ["m1"]
    assert view["proofCount"] == 1
    assert view["basedOn"] == ["m1"]
    assert view["refinedAt"] == "2026-12-19T00:00:00+00:00"
    assert view["contractVersion"] == 0  # 旧行未盖契约章，读面归一并如实标注

    plain = EntityNode(id="person:1", name="张三", entity_type="person", metadata={})
    assert observationView(plain) is None


# ────────────────────────────────────────────────────────────
# 归纳写入点接入
# ────────────────────────────────────────────────────────────


def test_inductionSchemaCarriesObservationContract(monkeypatch):
    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    from neurova.cognitive_layers.memory_layer.sleep_induction import runSleepInduction

    manager = _FakeManager([
        _row("m1", "部署失败后回滚到上一版本", [1.0, 0.0]),
        _row("m2", "发布出错时回滚上一版本", [0.99, 0.1]),
    ])
    graph = DependencyGraph()
    stats = runSleepInduction(
        manager,
        lambda p: '{"name": "回滚纪律", "pattern": "部署失败后回滚到上一版本"}',
        graph=graph,
    )
    assert stats["schemas"] == 1
    entity = stats["entities"][0]
    assert entity.metadata["contractVersion"] == 1
    assert sorted(entity.metadata["evidence"]) == ["m1", "m2"]
    assert entity.metadata["proofCount"] == 2
    assert sorted(entity.metadata["basedOn"]) == ["m1", "m2"]
    assert entity.metadata["refinedAt"] == entity.metadata["induced_at"]
    assert graph.get_entity(entity.id) is not None


def test_coreSchemaUpsertStampsContractAndBasedOn():
    from neurova.cognitive_layers.memory_layer import sleep_induction as si

    graph = DependencyGraph()
    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
        evidence=["mem-1", "mem-1"],
    )
    node = next(e for e in graph.entities.values() if e.metadata.get("name") == "发布节奏")
    assert node.metadata["contractVersion"] == 1
    assert node.metadata["proofCount"] == 1
    assert node.metadata["basedOn"] == ["mem-1"]
    assert node.metadata["refinedAt"]

    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周二"},
        evidence=["mem-2"],
        member_ids=["schema-1"],
    )
    assert node.metadata["contractVersion"] == 1
    assert node.metadata["proofCount"] == 2
    assert node.metadata["basedOn"] == ["schema-1"]
    assert node.metadata["refinedAt"]


# ────────────────────────────────────────────────────────────
# 版本历史（复用 memory_versions）
# ────────────────────────────────────────────────────────────


def test_recordConsolidatedObservationWritesVersionHistory():
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        getObservationHistory,
        recordConsolidatedObservation,
    )

    graph = DependencyGraph()
    graph.add_entity(_observation())
    stored = graph.get_entity("core_schema:agentA:1")
    vc = MemoryVersionControl()

    recordConsolidatedObservation(stored, version_control=vc, description="first")
    history = getObservationHistory(vc, stored.id, stored.scope)
    assert len(history) == 1
    assert history[0]["memory_id"] == stored.id
    assert history[0]["content"] == "发布日固定为周五"
    assert history[0]["description"] == "first"

    recordConsolidatedObservation(stored, version_control=vc, description="second")
    history = getObservationHistory(vc, stored.id, stored.scope)
    assert len(history) == 2
    assert {item["description"] for item in history} == {"first", "second"}

    # 作用域隔离：别的作用域读不到
    assert getObservationHistory(vc, stored.id, ("other", "x", "y", "direct")) == []


def test_recordConsolidatedObservationRejectsInvalidWithoutSnapshot():
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        ObservationContractError,
        recordConsolidatedObservation,
    )

    graph = DependencyGraph()
    bad = EntityNode(
        id="core_schema:bad:1",
        name="无证据",
        entity_type="core_schema",
        metadata={"pattern": "p", "scope": ["a", "n", "u"]},
    )
    graph.add_entity(bad)
    vc = MemoryVersionControl()
    with pytest.raises(ObservationContractError):
        recordConsolidatedObservation(graph.get_entity(bad.id), version_control=vc)
    assert vc.get_version_history(bad.id) == []


# ────────────────────────────────────────────────────────────
# API 读面
# ────────────────────────────────────────────────────────────


def test_observationEndpointReturnsContractAndHistoryWithScopeGate(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.endpoints.memory import observation as observation_api
    from neurova.api.error_handlers import register_error_handlers
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        recordConsolidatedObservation,
    )

    vc = MemoryVersionControl()
    agent = types.SimpleNamespace(version_control=vc)
    state = types.SimpleNamespace(
        agents={"agentA": agent},
        get_agent=lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr("neurova.api.app.get_app_state", lambda: state)

    graph = get_dependency_graph()
    graph.add_entity(_observation())
    stored = graph.get_entity("core_schema:agentA:1")
    recordConsolidatedObservation(stored, version_control=vc, description="seed")

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(observation_api.router, prefix="/api/v1/memory")
    with TestClient(app) as client:
        ok = client.get(
            "/api/v1/memory/core_schema:agentA:1/observation",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("alice"),
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()
        data = body.get("data") or body
        assert data["observation"]["contractVersion"] == 1
        assert data["observation"]["evidenceIds"] == ["mem-1"]
        assert data["observation"]["proofCount"] == 1
        assert data["observation"]["basedOn"] == ["mem-1"]
        assert data["history_available"] is True
        assert data["count"] >= 1
        assert data["versions"][0]["content"] == "发布日固定为周五"

        other = client.get(
            "/api/v1/memory/core_schema:agentA:1/observation",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("bob"),
        )
        assert other.status_code == 404, other.text
