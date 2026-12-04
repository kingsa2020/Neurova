# -*- coding: utf-8 -*-
"""AH-11 K1 红灯：未来/过期事实不得参与当前值裁决（record 路径 + content-key 折回）。

对齐 v14 冻结基线：
- future 计划不得 supersede 当前值（record 是主 supersede 路径）；
- 已过期（valid_until<=now）新/旧事实不得参与当前值裁决；
- content-key 折回遇到 non-active 旧行 → 抛 state_new_not_effective 前缀；
- D-27 读数函数默认 on、off 逃生。
"""

from __future__ import annotations

import datetime

import pytest

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_ah11"
TENANT = "tenant_ah11"
NOW = datetime.datetime.now(datetime.timezone.utc)


def _iso(days: float = 0.0, hours: float = 0.0) -> str:
    return (NOW + datetime.timedelta(days=days, hours=hours)).isoformat()


def _admit(store, subject, predicate, obj, *, validFrom=None, validUntil=None,
           content=None, medium="entry:t1"):
    statement = content or "%s %s %s" % (subject, predicate, obj)
    return productionAdmissionGate(store).admit(AdmissionRequest(
        agentId=AGENT, tenantId=TENANT, subjectLabel=subject,
        predicateTermId=predicate, objectTerm=obj, content=statement,
        validFrom=validFrom, validUntil=validUntil,
        assertions=[{"actorType": "pipeline", "actorId": "ah11-red",
                     "mediumRef": medium, "statementText": statement}],
        activityKind="extract", activityBasis="ah11-k1-red",
    ))


def _fact(store, factId):
    with store._lock:
        return store._conn.execute(
            "SELECT * FROM knowledge_facts WHERE fact_id = ?", (factId,)).fetchone()


def _status(store, factId):
    row = _fact(store, factId)
    return row["status"] if row else "missing"


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def test_futurePlanDoesNotSupersedeCurrent(store):
    """未来计划（valid_from 在将来）不得把当前值 supersede。"""
    current = _admit(store, "订单D", "交付日期", "12月10日",
                     validFrom=_iso(-1)).factId
    future = _admit(store, "订单D", "交付日期", "12月20日",
                    validFrom=_iso(0, 1)).factId

    assert _status(store, current) == "active", \
        "未来计划写入后当前值必须仍 active（今天红：record 的 most_recent 已取代）"
    assert _status(store, future) == "active", "未来计划行本身保留为计划"
    with store._lock:
        visible = [r["fact_id"] for r in store._conn.execute(
            "SELECT fact_id FROM knowledge_facts WHERE status = 'active'").fetchall()]
    assert current in visible and future in visible


def test_skippedConflictAudited(store):
    """跳过成账必须留可读审计（receipt.auditIds → store.activity）。"""
    current = _admit(store, "订单D", "交付日期", "12月10日",
                     validFrom=_iso(-1)).factId
    receipt = _admit(store, "订单D", "交付日期", "12月20日",
                     validFrom=_iso(0, 1))
    assert _status(store, current) == "active"
    assert receipt.auditIds, "跳过成账必须把审计 id 写进回执（今天红：无 auditIds）"
    activity = store.activity(receipt.auditIds[0])
    assert activity is not None and activity["activity_kind"] == "conflict_skipped"
    assert activity["inputs"].get("reason") in ("member_lt_2", "no_value_distinct")


def test_expiredNewFactRejected(store):
    """已过期窗口的新事实（has_state 之外的普通谓词按 v14 仅窗口过期也应拒）。

    v14 口径：window-expired（status 仍 active）→ `state_new_not_effective:<reason>`。
    今天红：返回 200 并取代当前值。
    """
    current = _admit(store, "订单D", "has_state", "created",
                     validFrom=_iso(-1)).factId
    with pytest.raises(ValueError) as exc:
        _admit(store, "订单D", "has_state", "paid",
               validFrom=_iso(-10), validUntil=_iso(-2))
    assert "state_new_not_effective" in str(exc.value)
    assert _status(store, current) == "active"


def test_expiredActiveOldDoesNotWin(store):
    """已过期仍 active 的旧事实即使更新，也不得赢过当前值（同谓词组）。"""
    # 旧值：直写构造（历史导入路径），窗口已过且 recorded_at 更晚——
    # 今天写当前值时 record 会凭 most_recent 让它赢。
    subjectKey = store.upsertSubject(AGENT, "订单D", tenantId=TENANT)
    old = store.upsertFact(
        AGENT, subjectKey, "交付日期", "11月01日", "订单D 交付日期 11月01日（历史）",
        validFrom=_iso(-10), validUntil=_iso(-2), recordedAt=_iso(-0.01),
        tenantId=TENANT)
    current = _admit(store, "订单D", "交付日期", "12月10日",
                     validFrom=_iso(-1)).factId

    assert _status(store, current) == "active", \
        "过期旧值不得取代当前值（今天红：旧值 most_recent 胜出）"
    assert old not in store.effectiveFactIds([old], tenantId=TENANT),         "过期旧值不在当前有效集（窗口已过，即使 status 仍 active）"


def test_contentKeyFoldNonActiveRaises(store):
    """同 content 折回到 non-active 旧行（A→B→retract B→重写 A）→ 抛错，不静默成功。"""
    first = _admit(store, "订单D", "has_state", "created").factId
    second = _admit(store, "订单D", "has_state", "paid").factId
    with store._lock, store._conn:
        store._conn.execute(
            "UPDATE knowledge_facts SET status='retracted', retracted_at=?"
            " WHERE fact_id = ?", (_iso(), second))

    with pytest.raises(ValueError) as exc:
        _admit(store, "订单D", "has_state", "created")  # 同 content 折回 first
    assert "state_new_not_effective" in str(exc.value)
    assert _status(store, first) == "superseded", "旧行状态不被回写为当前值"


def test_switchDefaultOnAndOff(monkeypatch):
    """D-27 读数：默认 on、off 生效、非法值回落 on。"""
    from neurova.knowledge.foundation.conflict_judge import (
        temporalConflictWindowMode,
    )

    monkeypatch.delenv("NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW", raising=False)
    assert temporalConflictWindowMode() == "on"
    monkeypatch.setenv("NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW", "off")
    assert temporalConflictWindowMode() == "off"
    monkeypatch.setenv("NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW", "bogus")
    assert temporalConflictWindowMode() == "on"

def _machineFixture(store):
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    reg = OntologyTermRegistry(store)
    reg.register("Order", "concept", label="订单", tenantId=TENANT)
    sm = StateMachineRegistry(store)
    sm.register("Order", tenantId=TENANT, states=["created", "paid", "shipped"],
                transitions=[{"from": "created", "to": "paid"},
                             {"from": "paid", "to": "shipped"}],
                initialState="created")
    key = store.upsertSubject(AGENT, "订单M", typeTermId="Order", tenantId=TENANT)
    return sm, key


def test_stateFutureDefersWithoutSupersede(store):
    """has_state 未来新状态只落计划行（deferred），不取代当前状态（D-27 on）。"""
    _sm, _key = _machineFixture(store)
    current = _admit(store, "订单M", "has_state", "created",
                     validFrom=_iso(-1)).factId
    receipt = _admit(store, "订单M", "has_state", "paid",
                     validFrom=_iso(0, 1))
    assert "state_transition_deferred" in (receipt.segmentsApplied or []),         "未来状态迁移必须标记 deferred（今天红：直接 supersede 且无段）"
    assert _status(store, current) == "active",         "当前状态不得被未来计划取代（今天红：被 supersede）"


def test_currentStateReturnsNewest(store):
    """双当前 has_state 行时 currentState 取最新写入（recorded_at DESC）。"""
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    key = store.upsertSubject(AGENT, "订单N", tenantId=TENANT)
    store.upsertFact(AGENT, key, "has_state", "created", "订单N 状态 created",
                     recordedAt=_iso(-0.01), tenantId=TENANT)
    store.upsertFact(AGENT, key, "has_state", "paid", "订单N 状态 paid",
                     recordedAt=_iso(-0.005), tenantId=TENANT)
    sm = StateMachineRegistry(store)
    assert sm.currentState(AGENT, key, tenantId=TENANT) == "paid",         "currentState 必须取最新写入（今天红：取插入序第一行 created）"

