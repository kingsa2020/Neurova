# -*- coding: utf-8 -*-
"""AH-6 E1 红灯：v61 外部键、受控入口、租户显式性、strictTenant、event 记录种类。

对齐合并文档 v6 §2.2/§2.4 红 #1–#7、#15。
"""

from __future__ import annotations

import datetime

import pytest

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_ah6_e1"
TENANT = "tenant_ah6_e1"
NOW = datetime.datetime.now(datetime.timezone.utc).isoformat()


def _assertion(text: str) -> dict:
    return {"actorType": "pipeline", "actorId": "ah6-e1-red",
            "mediumRef": "entry:e1", "statementText": text}


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def test_v61ExternalKeyColumn():
    """v61：knowledge_subjects 增 external_key + 部分唯一索引，版本号前移。"""
    s = KnowledgeFactStore(":memory:")
    try:
        cols = [r[1] for r in s._conn.execute(
            "PRAGMA table_info(knowledge_subjects)").fetchall()]
        assert "external_key" in cols, "v61 未落 external_key 列"
        idx = [r[1] for r in s._conn.execute(
            "PRAGMA index_list(knowledge_subjects)").fetchall()]
        assert "ux_subject_external" in idx, "v61 未落部分唯一索引"
        assert s._conn.execute("PRAGMA user_version").fetchone()[0] >= 61
    finally:
        s.close()


def test_externalKeyRoundTripAndTenantRequired(store):
    key = store.upsertSubject(AGENT, "订单A", externalKey="source:erp:1",
                              tenantId=TENANT)
    again = store.upsertSubject(AGENT, "订单A", externalKey="source:erp:1",
                                tenantId=TENANT)
    assert key == again
    with pytest.raises(ValueError):
        store.upsertSubject(AGENT, "订单B", externalKey="source:erp:2",
                            tenantId="   ")


def test_externalKeyLabelTypeMismatchRaises(store):
    store.upsertSubject(AGENT, "订单A", externalKey="source:erp:1",
                        typeTermId="Order", tenantId=TENANT)
    with pytest.raises(ValueError):
        store.upsertSubject(AGENT, "订单B", externalKey="source:erp:1",
                            tenantId=TENANT)
    with pytest.raises(ValueError):
        store.upsertSubject(AGENT, "订单A", externalKey="source:erp:1",
                            typeTermId="Other", tenantId=TENANT)


def test_externalKeyReservedEventNamespace(store):
    with pytest.raises(ValueError):
        store.upsertSubject(AGENT, "事件X", externalKey="event:abc#c:0#s:0",
                            tenantId=TENANT)


def test_labelThenKeyConverges(store):
    key = store.upsertSubject(AGENT, "订单C", tenantId=TENANT)
    keyed = store.upsertSubject(AGENT, "订单C", externalKey="source:erp:3",
                                tenantId=TENANT)
    assert key == keyed
    with store._lock:
        row = store._conn.execute(
            "SELECT external_key FROM knowledge_subjects WHERE subject_key = ?",
            (key,)).fetchone()
    assert row["external_key"] == "source:erp:3"


def test_admissionStrictTenantRejectsBlank(store):
    gate = productionAdmissionGate(store)
    with pytest.raises(ValueError):
        gate.admit(AdmissionRequest(
            agentId=AGENT, tenantId="   ", subjectLabel="订单D",
            predicateTermId="备注", objectTerm="x", content="订单D 备注 x",
            strictTenant=True,
            assertions=[_assertion("订单D 备注 x")],
        ))


def test_admissionKeyBypassesSimilarity(store):
    gate = productionAdmissionGate(store)
    store.upsertSubject(AGENT, "远山能源科技", tenantId=TENANT)
    keyed = store.upsertSubject(AGENT, "远山能源", externalKey="source:erp:9",
                                tenantId=TENANT)
    receipt = gate.admit(AdmissionRequest(
        agentId=AGENT, tenantId=TENANT, subjectLabel="远山能源",
        subjectExternalKey="source:erp:9", predicateTermId="备注",
        objectTerm="x", content="远山能源 备注 x",
        assertions=[_assertion("远山能源 备注 x")],
    ))
    assert receipt.subjectKey == keyed, "带键请求不得被相似度合并到另一主体"


def test_eventRecordKindGuard(store):
    gate = productionAdmissionGate(store)
    with pytest.raises(ValueError):
        gate.admit(AdmissionRequest(
            agentId=AGENT, tenantId=TENANT, subjectLabel="订单E",
            predicateTermId="hasParticipant", objectTerm="张伟",
            content="订单E hasParticipant 张伟", recordKind="event",
            subjectExternalKey="source:erp:not-event",
            assertions=[_assertion("订单E hasParticipant 张伟")],
        ))
    with pytest.raises(ValueError):
        gate.admit(AdmissionRequest(
            agentId=AGENT, tenantId=TENANT, subjectLabel="订单E",
            predicateTermId="hasParticipant", objectTerm="张伟",
            content="订单E hasParticipant 张伟", recordKind="triple",
            assertions=[_assertion("订单E hasParticipant 张伟")],
        ))


def test_tenantExplicitMarker(tmp_path):
    """条目入库保留租户显式性：省略/None/空白→False，显式→True，重载不抹 True。"""
    from neurova.knowledge.repository import KnowledgeRepository

    repo = KnowledgeRepository(str(tmp_path))
    omitted = repo.create_knowledge("a1", "t1", "内容一")
    explicit = repo.create_knowledge("a1", "t2", "内容二", tenant_id="t9")
    blank = repo.create_knowledge("a1", "t3", "内容三", tenant_id="   ")
    none = repo.create_knowledge("a1", "t4", "内容四", tenant_id=None)
    assert omitted["tenant_explicit"] is False
    assert explicit["tenant_explicit"] is True
    assert blank["tenant_explicit"] is False
    assert none["tenant_explicit"] is False
    assert omitted["tenant_id"] == "default"
    assert explicit["tenant_id"] == "t9"
    # 重载：_migrate_entry 只补缺失，不得把 True 抹回 False
    item = dict(explicit)
    repo._migrate_entry(item)
    assert item["tenant_explicit"] is True
