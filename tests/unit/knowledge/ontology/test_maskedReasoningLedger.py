# -*- coding: utf-8 -*-
"""U6 MIE 归因指标与推理账本：F1 可计算、无标注如实 unevidenced、
矛盾计数带 basis、默认只读行为不变。
"""
from __future__ import annotations

import pytest

from neurova.benchmark.masked_reasoning import (
    iterateInference,
    maskAndComplete,
    necessaryPremises,
)
from neurova.knowledge.foundation.admission import productionAdmissionGate
from neurova.knowledge.ontology.inference_ledger import InferenceLedger
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry
from tests.unit.knowledge.ontology.test_maskedReasoning import (
    REACH,
    _admit,
    _row,
    _storeWithRules,
)


def _ledgerCount(store) -> int:
    return int(store._conn.execute(
        "SELECT COUNT(*) FROM inference_ledger").fetchone()[0])


def testDefaultMaskAndCompleteKeepsReadOnlyAndWritesNoLedger(tmp_path):
    store, _ids, derived = _storeWithRules(tmp_path, twoPaths=True)
    beforeCount = store.factCount()
    beforeVersion = int(store._conn.execute("PRAGMA user_version").fetchone()[0])

    report = maskAndComplete(
        store, [_row(store, derived)], tenantId="default", agentId="default"
    )

    assert report["readonly"]["written"] is False
    assert store.factCount() == beforeCount
    assert int(store._conn.execute(
        "PRAGMA user_version").fetchone()[0]) == beforeVersion
    assert _ledgerCount(store) == 0


def testMaskAndCompleteRecordsOneReportPerCase(tmp_path):
    store, _ids, derived = _storeWithRules(tmp_path, twoPaths=True)
    ledger = InferenceLedger(store)

    report = maskAndComplete(
        store, [_row(store, derived)], tenantId="default", agentId="default",
        ledger=ledger,
    )

    rows = ledger.list(tenantId="default", agentId="default")
    assert len(rows) == len(report["cases"]) == 1
    assert rows[0]["operator"] == "deduce"
    assert rows[0]["goal"] == report["cases"][0]["goal"]
    assert rows[0]["result"]["reconstructed"] is True
    assert report["readonly"]["written"] is False


def testMaskAndCompleteRecordFalseKeepsLedgerEmpty(tmp_path):
    store, _ids, derived = _storeWithRules(tmp_path, twoPaths=True)
    ledger = InferenceLedger(store)

    maskAndComplete(
        store, [_row(store, derived)], tenantId="default", agentId="default",
        ledger=ledger, record=False,
    )

    assert ledger.list(tenantId="default", agentId="default") == []


def testMaskAndCompleteRejectsRecordWithoutLedger(tmp_path):
    store, _ids, derived = _storeWithRules(tmp_path, twoPaths=True)

    with pytest.raises(ValueError, match="ledger"):
        maskAndComplete(
            store, [_row(store, derived)], tenantId="default",
            agentId="default", record=True,
        )


def testCompletionAttributionF1IsMeasured(tmp_path):
    store, _ids, derived = _storeWithRules(tmp_path, twoPaths=True)

    report = maskAndComplete(
        store, [_row(store, derived)], tenantId="default", agentId="default"
    )

    attribution = report["attribution"]
    assert attribution["state"] == "measured"
    assert attribution["precision"] == 1.0
    assert attribution["recall"] == 1.0
    assert attribution["f1"] == 1.0
    assert attribution["basis"] == "masked_expected_vs_derived"


def testMissingCompletionF1IsZeroNotUnevidenced(tmp_path):
    store, ids, derived = _storeWithRules(tmp_path, twoPaths=True)

    report = maskAndComplete(
        store,
        [_row(store, derived), _row(store, ids["q"]), _row(store, ids["s"])],
        tenantId="default",
        agentId="default",
    )

    attribution = report["attribution"]
    assert attribution["state"] == "measured"
    assert attribution["recall"] == 0.0
    assert attribution["f1"] == 0.0


def testNecessaryPremisesAttributionIsUnevidencedWithoutAnnotation(tmp_path):
    store, ids, derivedReach = _storeWithRules(tmp_path, twoPaths=False)
    premiseIds = [
        row["premise_fact_id"]
        for row in store._derivationLedger.premisesOf(derivedReach)
    ]

    report = necessaryPremises(
        store,
        {"subject": "A", "predicate": REACH, "object": "C"},
        premiseIds,
        tenantId="default",
        agentId="default",
    )

    attribution = report["attribution"]
    assert attribution["state"] == "unevidenced"
    assert attribution["precision"] is None
    assert attribution["recall"] is None
    assert attribution["f1"] is None
    assert attribution["basis"] == "no_annotation"


def testNecessaryPremisesAttributionMeasuredWithAnnotation(tmp_path):
    store, ids, derivedReach = _storeWithRules(tmp_path, twoPaths=False)
    premiseIds = [
        row["premise_fact_id"]
        for row in store._derivationLedger.premisesOf(derivedReach)
    ]

    report = necessaryPremises(
        store,
        {"subject": "A", "predicate": REACH, "object": "C"},
        premiseIds + [ids["u"]],
        tenantId="default",
        agentId="default",
        annotated=[ids["q"], ids["r"], ids["u"]],
    )

    attribution = report["attribution"]
    assert attribution["state"] == "measured"
    assert attribution["precision"] == 1.0
    assert attribution["recall"] == pytest.approx(0.6667)
    assert attribution["f1"] == pytest.approx(0.8)


def testNecessaryPremisesRecordsCounterfactReport(tmp_path):
    store, ids, derivedReach = _storeWithRules(tmp_path, twoPaths=False)
    premiseIds = [
        row["premise_fact_id"]
        for row in store._derivationLedger.premisesOf(derivedReach)
    ]
    ledger = InferenceLedger(store)

    report = necessaryPremises(
        store,
        {"subject": "A", "predicate": REACH, "object": "C"},
        premiseIds,
        tenantId="default",
        agentId="default",
        ledger=ledger,
    )

    rows = ledger.list(tenantId="default", agentId="default")
    assert len(rows) == 1
    assert rows[0]["operator"] == "counterfact"
    assert rows[0]["goal"]["predicate"] == REACH
    assert set(rows[0]["result"]["necessary"]) == set(report["necessary"])


def testContradictionCountDetectsValueConflictWithBasis(tmp_path):
    store, ids, derived = _storeWithRules(tmp_path, twoPaths=True)
    # keep_both 让冲突保持 pending（否则自动裁决会把旧值取代掉，检测面看不到）。
    OntologyTermRegistry(store).register(
        "q", "relation", conflictPolicy="keep_both")
    gate = productionAdmissionGate(store)
    _admit(gate, "A", "q", "B2")

    report = maskAndComplete(
        store, [_row(store, ids["q"])], tenantId="default", agentId="default"
    )

    contradictions = report["contradictions"]
    assert contradictions["count"] == 1
    assert contradictions["basis"] == "knowledgeConflictJudge.detect"


def testContradictionCountIsExplicitZeroWithBasisWhenClean(tmp_path):
    store, _ids, derived = _storeWithRules(tmp_path, twoPaths=True)

    report = maskAndComplete(
        store, [_row(store, derived)], tenantId="default", agentId="default"
    )

    contradictions = report["contradictions"]
    assert contradictions["count"] == 0
    assert contradictions["basis"] == "knowledgeConflictJudge.detect"


def testIterateInferenceRecordsReport(tmp_path):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=False)
    ledger = InferenceLedger(store)

    def infer(goal):
        if goal == "g1":
            return {"proved": True, "fact": "g2"}
        return {"proved": False, "reason": "no_rule"}

    report = iterateInference(
        ["g1", "g3"], infer, budget=3, tenantId="default", agentId="default",
        ledger=ledger,
    )

    rows = ledger.list(tenantId="default", agentId="default")
    assert len(rows) == 1
    assert rows[0]["operator"] == "iterateInference"
    assert rows[0]["goal"]["goals"] == ["g1", "g3"]
    assert rows[0]["result"]["inferred"] == report["inferred"] == ["g2"]


def testReplayCounterfactReportIsStableAgainstCurrentFacts(tmp_path):
    store, ids, derivedReach = _storeWithRules(tmp_path, twoPaths=False)
    premiseIds = [
        row["premise_fact_id"]
        for row in store._derivationLedger.premisesOf(derivedReach)
    ]
    ledger = InferenceLedger(store)
    necessaryPremises(
        store,
        {"subject": "A", "predicate": REACH, "object": "C"},
        premiseIds,
        tenantId="default",
        agentId="default",
        ledger=ledger,
    )

    replay = ledger.replayCounterfact(tenantId="default", agentId="default")

    assert replay["replayed"] == 1
    assert replay["stable"] == 1
    assert replay["drifted"] == 0
    assert replay["items"][0]["report_id"]
    assert set(replay["items"][0]["replayedNecessary"]) == {
        ids["q"], ids["r"],
    }


def testReplayCounterfactDetectsDriftAfterPremiseRetracted(tmp_path):
    store, ids, derivedReach = _storeWithRules(tmp_path, twoPaths=False)
    premiseIds = [
        row["premise_fact_id"]
        for row in store._derivationLedger.premisesOf(derivedReach)
    ]
    ledger = InferenceLedger(store)
    necessaryPremises(
        store,
        {"subject": "A", "predicate": REACH, "object": "C"},
        premiseIds,
        tenantId="default",
        agentId="default",
        ledger=ledger,
    )
    store.retract(ids["q"], "replay drift")

    replay = ledger.replayCounterfact(tenantId="default", agentId="default")

    assert replay["replayed"] == 1
    assert replay["drifted"] == 1
    item = replay["items"][0]
    assert item["status"] == "drifted"
    assert item["reason"] == "goal_not_proven"
    assert set(item["removed"]) == {ids["q"], ids["r"]}


def testReplayCounterfactComputesF1WhenAnnotationProvided(tmp_path):
    store, ids, derivedReach = _storeWithRules(tmp_path, twoPaths=False)
    premiseIds = [
        row["premise_fact_id"]
        for row in store._derivationLedger.premisesOf(derivedReach)
    ]
    ledger = InferenceLedger(store)
    necessaryPremises(
        store,
        {"subject": "A", "predicate": REACH, "object": "C"},
        premiseIds,
        tenantId="default",
        agentId="default",
        ledger=ledger,
    )

    replay = ledger.replayCounterfact(
        tenantId="default",
        agentId="default",
        annotatedByGoal={
            "A|%s|C" % REACH: [ids["q"], ids["r"]],
        },
    )

    attribution = replay["items"][0]["attribution"]
    assert attribution["state"] == "measured"
    assert attribution["f1"] == 1.0
