# -*- coding: utf-8 -*-
"""根因语义卡红灯：三元组身份（同 content 异三元组新建；同三元组异 content 同行）。"""

from __future__ import annotations

import datetime

import pytest

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_triple_id"
TENANT = "default"


def _req(subject, predicate, obj, content, *, tenant=TENANT, medium="ah6-root",
         reject=False):
    return AdmissionRequest(
        agentId=AGENT, tenantId=tenant, subjectLabel=subject,
        predicateTermId=predicate, objectTerm=obj, content=content,
        rejectOnTripleConflict=reject,
        assertions=[{"actorType": "pipeline", "actorId": "triple-id",
                     "mediumRef": medium, "statementText": content}],
    )


@pytest.fixture()
def gate():
    store = KnowledgeFactStore(":memory:")
    yield productionAdmissionGate(store), store
    store.close()


def test_sameContentDifferentTripleCreatesSecondFact(gate):
    g, store = gate
    first = g.admit(_req("甲", "located_in", "上海", "甲位于上海"))
    second = g.admit(_req("甲", "near_xyz", "上海", "甲位于上海"))
    assert second.factId != first.factId, "同 content 异谓词不得折回第一行"
    with store._lock:
        n = store._conn.execute(
            "SELECT COUNT(*) FROM knowledge_facts WHERE tenant_id = ?",
            (TENANT,)).fetchone()[0]
    assert n == 2
    assert second.dedupedByContent is None


def test_sameTripleDifferentContentSharesOneFact(gate):
    g, store = gate
    first = g.admit(_req("甲", "located_in", "上海", "甲位于上海"))
    second = g.admit(_req("甲", "located_in", "上海", "甲公司总部位于上海"))
    assert second.factId == first.factId, "同三元组异 content 应同一行"
    assert len(store.assertions(first.factId)) == 2, "新 content 应追加为断言证据"


def test_rejectOnTripleConflictBlocksCrossTripleRace(gate):
    g, store = gate
    g.admit(_req("甲", "located_in", "上海", "甲位于上海"))
    with pytest.raises(ValueError, match="content_triple_conflict"):
        g.admit(_req("甲", "near_xyz", "上海", "甲位于上海", reject=True))
    with store._lock:
        n = store._conn.execute(
            "SELECT COUNT(*) FROM knowledge_facts WHERE tenant_id = ?",
            (TENANT,)).fetchone()[0]
    assert n == 1, "导入兜底拒收不得折回也不得新建"
