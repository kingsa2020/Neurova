# -*- coding: utf-8 -*-
"""O1 CQ 自动正确率：规则可推导子集用独立 oracle 对拍真实引擎。

CQ-03（传递闭包）的 expected 不再由人工填写：用 Python 朴素 BFS 从同一批
active 事实算出期望，再与 `ForwardChainingEngine.transitiveClosure` 的 SQL
CTE 结果逐主体比对。两者不一致即 accuracy 下降，人工只需校准异常项。
"""
from __future__ import annotations

import pytest

from neurova.benchmark.cq_accuracy import evaluateCqAccuracy
from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture
def kb(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq_auto.db"))
    registry = OntologyTermRegistry(store)
    registry.register("p", "relation")
    gate = productionAdmissionGate(store)
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)

    def admit(subject, obj):
        content = f"{subject} p {obj}"
        gate.admit(
            AdmissionRequest(
                agentId="default", subjectLabel=subject, predicateTermId="p",
                objectTerm=obj, content=content,
                assertions=[{
                    "actorType": "pipeline", "actorId": "unit",
                    "mediumRef": "unit:cq", "statementText": content,
                }],
            ),
            allowPendingSegments=True,
        )

    admit("A", "B")
    admit("B", "C")
    yield store, engine
    store.close()


def testTransitiveClosureMatchesIndependentOracle(kb):
    store, engine = kb

    reports = evaluateCqAccuracy(store, engine)

    cq03 = next(item for item in reports if item["cqId"] == "CQ-03")
    assert cq03["accuracyState"] == "measured"
    assert cq03["caseCount"] == 2
    assert cq03["accuracy"] == 1.0


def testEngineMismatchDropsAccuracy(kb, monkeypatch):
    store, engine = kb
    monkeypatch.setattr(
        engine, "transitiveClosure",
        lambda agentId, predicate: [("broken", "answer")],
    )

    reports = evaluateCqAccuracy(store, engine)

    cq03 = next(item for item in reports if item["cqId"] == "CQ-03")
    assert cq03["accuracyState"] == "measured"
    assert cq03["accuracy"] == 0.0


def testDirectRelationsMatchFactsForSubject(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq02.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    keyA = store.upsertSubject("default", "A")
    store.upsertSubject("default", "B")
    store.upsertFact("default", keyA, "p", "B", "A p B")
    store.upsertFact("default", keyA, "q", "B", "A q B")

    reports = evaluateCqAccuracy(store, engine)

    cq02 = next(item for item in reports if item["cqId"] == "CQ-02")
    assert cq02["accuracyState"] == "measured"
    assert cq02["accuracy"] == 1.0
    assert cq02["caseCount"] == 1
    store.close()


def testDirectRelationMismatchDropsAccuracy(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "cq02bad.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    keyA = store.upsertSubject("default", "A")
    store.upsertFact("default", keyA, "p", "B", "A p B")
    store.upsertFact("default", keyA, "q", "B", "A q B")
    original = store.factsForSubject
    monkeypatch.setattr(
        store, "factsForSubject",
        lambda subjectKey: [
            row for row in original(subjectKey)
            if row["predicate_term_id"] != "q"
        ],
    )

    reports = evaluateCqAccuracy(store, engine)

    cq02 = next(item for item in reports if item["cqId"] == "CQ-02")
    assert cq02["accuracy"] == 0.0
    store.close()


def testNoFactsIsUnevidenced(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "empty.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)

    reports = evaluateCqAccuracy(store, engine)

    cq03 = next(item for item in reports if item["cqId"] == "CQ-03")
    assert cq03["accuracyState"] == "unevidenced"
    assert cq03["accuracy"] is None
    store.close()
