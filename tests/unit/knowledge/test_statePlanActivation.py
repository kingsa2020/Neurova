# -*- coding: utf-8 -*-
"""AH-13 批 1：v64 计划列/读面租户与 bitemporal 计划过滤（先红后绿）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_ah13_batch1"
TENANT = "tenant_ah13_batch1"


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def _fact(store, *, subject="甲", predicate="located_in", obj="上海",
          content="甲位于上海", tenant=TENANT, validFrom=None):
    key = store.upsertSubject(AGENT, subject, tenantId=tenant)
    factId = store.upsertFact(AGENT, key, predicate, obj, content,
                              tenantId=tenant, validFrom=validFrom)
    return key, factId


def test_v64MigrationAddsPlanColumnsAndIndexes(store):
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 64
    cols = {r[1] for r in store._conn.execute("PRAGMA table_info(knowledge_facts)")}
    assert {"state_plan_status", "state_plan_reason",
            "state_plan_activated_at"} <= cols
    names = {r[0] for r in store._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_fact_state_plan_due" in names
    assert "ux_fact_planned_slot" in names


def test_plannedAndRejectedFactsAreInvisibleToBitemporal(store):
    key, factId = _fact(store)
    with store._lock, store._conn:
        store._conn.execute(
            "UPDATE knowledge_facts SET status='planned', state_plan_status='planned',"
            " valid_from='2999-01-01T00:00:00+00:00' WHERE fact_id=?", (factId,))
    asOf = "2999-01-02T00:00:00+00:00"
    assert store.factsBitemporal(AGENT, tenantId=TENANT, asOf=asOf) == []
    assert store.factsBitemporal(AGENT, tenantId=TENANT, knownAt=asOf) == []

    with store._lock, store._conn:
        store._conn.execute(
            "UPDATE knowledge_facts SET status='retracted',"
            " state_plan_status='rejected', retracted_at='2999-01-03T00:00:00+00:00'"
            " WHERE fact_id=?", (factId,))
    assert store.factsBitemporal(AGENT, tenantId=TENANT, asOf=asOf) == []


def test_activatedPlanHistoryRemainsBitemporalVisible(store):
    key, factId = _fact(store, validFrom="2999-01-01T00:00:00+00:00")
    with store._lock, store._conn:
        store._conn.execute(
            "UPDATE knowledge_facts SET state_plan_status='activated',"
            " state_plan_activated_at='2999-01-01T00:00:00+00:00'"
            " WHERE fact_id=?", (factId,))
    rows = store.factsBitemporal(AGENT, tenantId=TENANT,
                                 asOf="2999-01-02T00:00:00+00:00")
    assert [r["fact_id"] for r in rows] == [factId]


def test_currentStateRequiresTenantAndFilters(store):
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    key, _factId = _fact(store, predicate="has_state", obj="created",
                         content="甲状态 created")
    registry = StateMachineRegistry(store)
    with pytest.raises(TypeError):
        registry.currentState(AGENT, key)  # 新契约：tenant 必填 keyword
    with pytest.raises(ValueError):
        registry.currentState(AGENT, key, tenantId="")
    assert registry.currentState(AGENT, key, tenantId=TENANT) == "created"
    assert registry.currentState(AGENT, key, tenantId="tenant_other") == ""


def test_activeFactsRequireTenantAndFilter(store):
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    key, factId = _fact(store)
    registry = OntologyTermRegistry(store)
    with pytest.raises(TypeError):
        registry.activeFactsForPredicate(AGENT, key, "located_in")
    with pytest.raises(ValueError):
        registry.activeFactsForPredicate(AGENT, key, "located_in", tenantId="")
    assert [f["fact_id"] for f in registry.activeFactsForPredicate(
        AGENT, key, "located_in", tenantId=TENANT)] == [factId]
    assert registry.activeFactsForPredicate(
        AGENT, key, "located_in", tenantId="tenant_other") == []


def test_storeBacksUpBeforeV64Migration(tmp_path):
    db = tmp_path / "knowledge_facts.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE knowledge_facts (fact_id TEXT PRIMARY KEY, tenant_id TEXT,"
        " agent_id TEXT, subject_key TEXT, predicate_term_id TEXT,"
        " status TEXT, valid_from TEXT)")
    conn.execute("PRAGMA user_version = 63")
    conn.commit()
    conn.close()

    store = KnowledgeFactStore(str(db))
    try:
        assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 64
    finally:
        store.close()
    backups = list(Path(tmp_path).glob("knowledge_facts.pre_v64.*.db"))
    assert backups, "v64 迁移前必须留下 pre_v64 备份"
    assert backups[0].stat().st_size > 0