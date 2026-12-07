# -*- coding: utf-8 -*-
"""AH-13 批 1：v64 计划列/读面租户与 bitemporal 计划过滤（先红后绿）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_ah13_batch1"
TENANT = "tenant_ah13_batch1"


def _iso(hours: float) -> str:
    import datetime

    return (datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(hours=hours)).isoformat()


def _admit(store, label: str, state: str, *, validFrom=None):
    from neurova.knowledge.foundation.admission import (
        AdmissionRequest, productionAdmissionGate,
    )

    gate = productionAdmissionGate(store)
    return gate.admit(AdmissionRequest(
        agentId=AGENT, tenantId=TENANT, subjectLabel=label,
        predicateTermId="has_state", objectTerm=state,
        content="%s 状态 %s" % (label, state),
        validFrom=validFrom,
        assertions=[{"actorType": "pipeline", "actorId": "ah13-test",
                     "mediumRef": "ah13", "statementText": "%s 状态 %s" % (label, state)}]))


def _machineFixture(store):
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    reg = OntologyTermRegistry(store)
    reg.register("Order", "concept", label="订单", tenantId=TENANT)
    sm = StateMachineRegistry(store)
    sm.register("Order", tenantId=TENANT, states=["created", "paid", "shipped"],
                transitions=[{"from": "created", "to": "paid"},
                             {"from": "created", "to": "shipped"},
                             {"from": "paid", "to": "shipped"}],
                initialState="created")
    key = store.upsertSubject(AGENT, "订单M", typeTermId="Order", tenantId=TENANT)
    return sm, key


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

def test_futureStateCreatesPlannedRow(store):
    _sm, _key = _machineFixture(store)
    current = _admit(store, "订单M", "created", validFrom=_iso(-1))
    plan = _admit(store, "订单M", "paid", validFrom=_iso(1))
    assert "state_plan_created" in plan.segmentsApplied
    assert "state_transition_deferred" in plan.segmentsApplied
    row = store.fact(plan.factId)
    assert row["status"] == "planned"
    assert row["state_plan_status"] == "planned"
    assert store.fact(current.factId)["status"] == "active"


def test_sameSlotSecondPlanRejected(store):
    from neurova.knowledge.foundation.knowledge_facts import StatePlanError

    _sm, _key = _machineFixture(store)
    _admit(store, "订单M", "created", validFrom=_iso(-1))
    _admit(store, "订单M", "paid", validFrom=_iso(1))
    with pytest.raises(StatePlanError) as caught:
        _admit(store, "订单M", "shipped", validFrom=_iso(2))
    assert caught.value.code == "state_plan_already_pending"


def test_duePlanActivatesAndSupersedesOld(store):
    from neurova.knowledge.foundation.state_plan_activation import activateDueStatePlans

    _sm, key = _machineFixture(store)
    current = _admit(store, "订单M", "created", validFrom=_iso(-1))
    plan = _admit(store, "订单M", "paid", validFrom=_iso(1))
    result = activateDueStatePlans(store, AGENT, TENANT,
                                   subjectKey=key, now=_iso(2))
    assert result and result[0]["status"] == "active"
    assert store.fact(plan.factId)["status"] == "active"
    assert store.fact(current.factId)["status"] == "superseded"


def test_rejectPlannedRetainsEvidence(store):
    from neurova.knowledge.foundation.state_plan_activation import rejectStatePlan

    _sm, key = _machineFixture(store)
    _admit(store, "订单M", "created", validFrom=_iso(-1))
    plan = _admit(store, "订单M", "paid", validFrom=_iso(1))
    result = rejectStatePlan(store, plan.factId, tenantId=TENANT, agentId=AGENT,
                             reason="manual")
    assert result["state_plan_status"] == "rejected"
    row = store.fact(plan.factId)
    assert row["status"] == "retracted" and row["state_plan_reason"] == "manual"


def test_promoteLegacyFutureAndCurrentStateRead(store):
    from neurova.knowledge.foundation.state_plan_activation import promoteStatePlan
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    _sm, key = _machineFixture(store)
    _admit(store, "订单M", "created", validFrom=_iso(-1))
    legacy = store.upsertFact(AGENT, key, "has_state", "paid", "订单M 状态 paid",
                              validFrom=_iso(1), tenantId=TENANT)
    result = promoteStatePlan(store, legacy, tenantId=TENANT, agentId=AGENT,
                              now=_iso(0))
    assert result["state_plan_status"] == "planned"
    assert StateMachineRegistry(store).currentState(
        AGENT, key, tenantId=TENANT) == "created"


def test_earlyActualizationActivatesPlannedTarget(store):
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    _sm, key = _machineFixture(store)
    current = _admit(store, "订单M", "created", validFrom=_iso(-1))
    plan = _admit(store, "订单M", "paid", validFrom=_iso(1))
    early = _admit(store, "订单M", "paid", validFrom=_iso(-1))
    assert "state_plan_activated_early" in early.segmentsApplied
    assert store.fact(plan.factId)["status"] == "active"
    assert store.fact(current.factId)["status"] == "superseded"
    assert StateMachineRegistry(store).currentState(
        AGENT, key, tenantId=TENANT) == "paid"


def test_statePlanEndpointsActivateRejectList(store):
    import asyncio

    from neurova.api.endpoints import knowledge_ontology_state_plan as ko

    monkey = pytest.MonkeyPatch()
    monkey.setattr(ko, "_ontologyParts", lambda: (store, None, None))
    admin = {"role": "admin", "tenant_id": TENANT, "user_id": "1"}
    _sm, _key = _machineFixture(store)
    _admit(store, "订单M", "created", validFrom=_iso(-1))
    plan = _admit(store, "订单M", "paid", validFrom=_iso(1))
    with store._lock, store._conn:
        store._conn.execute(
            "UPDATE knowledge_facts SET valid_from=? WHERE fact_id=?",
            (_iso(-0.01), plan.factId))
    activated = asyncio.run(ko.activate_state_plans(
        agent_id=AGENT, current_user=admin))
    assert activated["data"]["items"][0]["status"] == "active"
    later = _admit(store, "订单M", "shipped", validFrom=_iso(3))
    rejected = asyncio.run(ko.reject_state_plan(
        fact_id=later.factId,
        body=ko.StatePlanRejectBody(reason="manual"),
        current_user=admin))
    assert rejected["data"]["state_plan_status"] == "rejected"
    listed = asyncio.run(ko.list_state_plans(
        agent_id=AGENT, status="", candidates="", current_user=admin))
    ids = {row["fact_id"] for row in listed["data"]["items"]}
    assert plan.factId in ids and later.factId in ids
    monkey.undo()


def test_d27OffKeepsLegacyFutureSupersede(store, monkeypatch):
    monkeypatch.setenv("NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW", "off")
    _sm, _key = _machineFixture(store)
    current = _admit(store, "订单M", "created", validFrom=_iso(-1))
    future = _admit(store, "订单M", "paid", validFrom=_iso(1))
    assert store.fact(future.factId)["status"] == "active"
    assert store.fact(future.factId)["state_plan_status"] == ""
    assert store.fact(current.factId)["status"] == "superseded"


def test_adoptOverdueLegacyDoubleActive(store):
    from neurova.knowledge.foundation.state_plan_activation import adoptOverdueStatePlan

    _sm, key = _machineFixture(store)
    current = _admit(store, "订单M", "created", validFrom=_iso(-1))
    legacy = store.upsertFact(AGENT, key, "has_state", "paid", "订单M 状态 paid",
                              validFrom=_iso(-0.5), tenantId=TENANT)
    result = adoptOverdueStatePlan(store, legacy, tenantId=TENANT, agentId=AGENT)
    assert result["state_plan_status"] == "activated"
    assert store.fact(legacy)["status"] == "active"
    assert store.fact(current.factId)["status"] == "superseded"
