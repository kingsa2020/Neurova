# -*- coding: utf-8 -*-
"""MIE-P0 掩码推理：掩码策略、补全基准、必要前提归因、只读零写。"""
from __future__ import annotations

from neurova.benchmark.masked_reasoning import (
    iterateInference,
    maskAndComplete,
    necessaryPremises,
    selectMaskedFacts,
)
from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

REACH = "reach"
PREDICATES = ("q", "r", "s", "t", "u", REACH)
RULE_VIA_Q = [
    {"atom": "q", "subject": "X", "object": "Z"},
    {"atom": "r", "subject": "Z", "object": "Y"},
]
RULE_VIA_S = [
    {"atom": "s", "subject": "X", "object": "Z"},
    {"atom": "t", "subject": "Z", "object": "Y"},
]


def _admit(gate, subject, predicate, obj):
    content = f"{subject} {predicate} {obj}"
    return gate.admit(
        AdmissionRequest(
            agentId="default",
            subjectLabel=subject,
            predicateTermId=predicate,
            objectTerm=obj,
            content=content,
            assertions=[{
                "actorType": "pipeline",
                "actorId": "mie-test",
                "mediumRef": "test:mie",
                "statementText": content,
            }],
        ),
        allowPendingSegments=True,
    ).factId


def _storeWithRules(tmp_path, *, twoPaths: bool):
    store = KnowledgeFactStore(str(tmp_path / "mie.db"))
    registry = OntologyTermRegistry(store)
    for predicate in PREDICATES:
        registry.register(predicate, "relation")
    gate = productionAdmissionGate(store)
    engine = ForwardChainingEngine(
        store, gateFactory=lambda st: productionAdmissionGate(st)
    )
    ids = {
        "q": _admit(gate, "A", "q", "B"),
        "r": _admit(gate, "B", "r", "C"),
        "u": _admit(gate, "A", "u", "E"),
    }
    engine.registerRule(
        "reach_via_q", REACH, RULE_VIA_Q, materialization="enforce"
    )
    if twoPaths:
        ids["s"] = _admit(gate, "A", "s", "D")
        ids["t"] = _admit(gate, "D", "t", "C")
        engine.registerRule(
            "reach_via_s", REACH, RULE_VIA_S, materialization="enforce"
        )
    derived = engine.fireAll(agentId="default")["derived"]
    derivedReach = _derivedReach(store, derived)
    return store, ids, derivedReach


def _derivedReach(store, derivedIds):
    subjectA = store.resolveSubjectKey("default", "A")
    for factId in derivedIds:
        row = store.fact(factId)
        if (
            row
            and row.get("subject_key") == subjectA
            and row.get("predicate_term_id") == REACH
            and row.get("object_term") == "C"
        ):
            return factId
    raise AssertionError("前向链未推出 A reach C")


def _row(store, factId):
    row = store.fact(factId)
    assert row is not None
    return row


def testSelectMaskedFactsIsDeterministicAndImportanceFirst():
    facts = [
        {"fact_id": "f1", "assertion_count": 1, "confidence": 0.9},
        {"fact_id": "f2", "assertion_count": 5, "confidence": 0.3},
        {"fact_id": "f3", "assertion_count": 3, "confidence": 0.6},
        {"fact_id": "f4", "assertion_count": 2, "confidence": 0.2},
    ]

    picked = selectMaskedFacts(facts, 0.5)

    assert [row["fact_id"] for row in picked] == ["f2", "f3"]
    assert selectMaskedFacts(facts, 0.0) == []
    assert len(selectMaskedFacts(facts, 1.0)) == 4


def testMaskedDerivedFactIsReconstructedByRulePath(tmp_path):
    store, ids, derived = _storeWithRules(tmp_path, twoPaths=True)
    before = store.factCount()

    report = maskAndComplete(
        store, [_row(store, derived)], tenantId="default", agentId="default"
    )

    case = report["cases"][0]
    assert case["goal"]["object"] == "C"
    assert case["operator"] == "deduce"
    assert case["reconstructed"] is True
    assert case["leaked"] is False
    assert report["metrics"]["exactRecall"] == 1.0
    assert report["metrics"]["leakRate"] == 0.0
    assert report["readonly"]["written"] is False
    assert store.factCount() == before


def testMaskingBothPathsIsHonestlyMissing(tmp_path):
    store, ids, derived = _storeWithRules(tmp_path, twoPaths=True)

    report = maskAndComplete(
        store,
        [_row(store, derived), _row(store, ids["q"]), _row(store, ids["s"])],
        tenantId="default",
        agentId="default",
    )

    assert report["metrics"]["exactRecall"] == 0.0
    assert report["metrics"]["missingPremiseRate"] == 1.0
    assert all(case["missing"] for case in report["cases"])


def testAnalogizeSeamIsUsedWhenProvided(tmp_path):
    store, _ids, derived = _storeWithRules(tmp_path, twoPaths=False)
    with store._lock, store._conn:
        store._conn.execute("UPDATE ontology_rules SET enabled = 0")

    report = maskAndComplete(
        store,
        [_row(store, derived)],
        tenantId="default",
        agentId="default",
        analogyFn=lambda goal: "C" if goal["object"] == "C" else None,
    )

    assert report["cases"][0]["operator"] == "analogize"
    assert report["cases"][0]["reconstructed"] is True


def testNecessaryPremisesAreAttributedByCounterfact(tmp_path):
    store, ids, derivedReach = _storeWithRules(tmp_path, twoPaths=False)
    premiseIds = [
        row["premise_fact_id"]
        for row in store._derivationLedger.premisesOf(derivedReach)
    ]
    assert set(premiseIds) == {ids["q"], ids["r"]}

    report = necessaryPremises(
        store,
        {"subject": "A", "predicate": REACH, "object": "C"},
        premiseIds + [ids["u"]],
        tenantId="default",
        agentId="default",
    )

    assert report["proved"] is True
    assert set(report["necessary"]) == {ids["q"], ids["r"]}
    assert ids["u"] not in report["necessary"]


def testIterateInferenceStopsAtFixedPoint():
    calls = []

    def infer(goal):
        calls.append(goal)
        if goal == "g1":
            return {"proved": True, "fact": "g2"}
        return {"proved": False, "reason": "no_rule"}

    report = iterateInference(["g1", "g3"], infer, budget=3)

    assert report["inferred"] == ["g2"]
    assert {item["goal"] for item in report["unresolved"]} == {"g3"}
    assert report["rounds"] <= 3
    assert calls.count("g1") == 1
