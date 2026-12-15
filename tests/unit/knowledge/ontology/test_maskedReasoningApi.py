# -*- coding: utf-8 -*-
"""MIE-P1 shadow 读面：admin 手动触发掩码推理，只读、返回报告。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

import neurova.knowledge.foundation as foundation
from neurova.api.endpoints.knowledge_observability import (
    InferenceReplayRequest,
    MaskedReasoningRequest,
    replayInferenceLedger,
    runMaskedReasoningShadow,
)
from neurova.benchmark.masked_reasoning import necessaryPremises
from neurova.knowledge.ontology.inference_ledger import InferenceLedger
from tests.unit.knowledge.ontology.test_maskedReasoning import REACH, _storeWithRules


def testShadowReadoutReturnsMaskedReasoningReport(tmp_path, monkeypatch):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=True)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    result = asyncio.run(
        runMaskedReasoningShadow(
            MaskedReasoningRequest(ratio=0.5, limit=5, agent_id="default"),
            {"role": "admin", "username": "root", "tenant_id": "default"},
        )
    )

    report = result["data"]
    assert result["code"] == 0
    assert report["maskedCount"] >= 1
    assert report["maskedCount"] <= 5
    assert report["readonly"]["written"] is False
    assert "metrics" in report and "cases" in report


def testShadowReadoutIsAdminOnly(tmp_path, monkeypatch):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=True)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            runMaskedReasoningShadow(
                MaskedReasoningRequest(ratio=0.5, limit=5, agent_id="default"),
                {"role": "user", "username": "alice"},
            )
        )

    assert exc.value.status_code == 403


def testShadowResponseWiresNecessaryPremisesAttribution(tmp_path, monkeypatch):
    store, ids, _derived = _storeWithRules(tmp_path, twoPaths=False)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    result = asyncio.run(
        runMaskedReasoningShadow(
            MaskedReasoningRequest(
                ratio=0.5,
                limit=5,
                agent_id="default",
                goal_subject="A",
                goal_predicate=REACH,
                goal_object="C",
                premise_ids=[ids["q"], ids["r"], ids["u"]],
                annotated_premise_ids=[ids["q"], ids["r"]],
            ),
            {"role": "admin", "username": "root", "tenant_id": "default"},
        )
    )

    attribution = result["data"]["premiseAttribution"]
    assert attribution["proved"] is True
    assert set(attribution["necessary"]) == {ids["q"], ids["r"]}
    assert attribution["attribution"]["state"] == "measured"
    assert attribution["attribution"]["f1"] == 1.0


def testShadowResponseWiresIterateInference(tmp_path, monkeypatch):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=True)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    result = asyncio.run(
        runMaskedReasoningShadow(
            MaskedReasoningRequest(
                ratio=0.5,
                limit=5,
                agent_id="default",
                iterate_goals=["A|%s|C" % REACH],
                iterate_budget=2,
            ),
            {"role": "admin", "username": "root", "tenant_id": "default"},
        )
    )

    iteration = result["data"]["iteration"]
    assert iteration["inferred"] == ["C"]
    assert iteration["unresolved"] == []
    assert iteration["rounds"] <= 2


def testShadowDefaultDoesNotWriteLedger(tmp_path, monkeypatch):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=True)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    result = asyncio.run(
        runMaskedReasoningShadow(
            MaskedReasoningRequest(ratio=0.5, limit=5, agent_id="default"),
            {"role": "admin", "username": "root", "tenant_id": "default"},
        )
    )

    assert result["data"]["readonly"]["written"] is False
    rows = store._conn.execute(
        "SELECT COUNT(*) FROM inference_ledger").fetchone()[0]
    assert rows == 0


def testShadowRecordsLedgerOnlyWhenExplicit(tmp_path, monkeypatch):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=True)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    result = asyncio.run(
        runMaskedReasoningShadow(
            MaskedReasoningRequest(
                ratio=0.5, limit=5, agent_id="default", record_ledger=True
            ),
            {"role": "admin", "username": "root", "tenant_id": "default"},
        )
    )

    assert result["data"]["ledger"]["recorded"] >= 1
    rows = InferenceLedger(store).list(tenantId="default", agentId="default")
    assert len(rows) == result["data"]["ledger"]["recorded"]


def testReplayEndpointRecomputesCounterfactReports(tmp_path, monkeypatch):
    store, ids, derivedReach = _storeWithRules(tmp_path, twoPaths=False)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)
    premiseIds = [
        row["premise_fact_id"]
        for row in store._derivationLedger.premisesOf(derivedReach)
    ]
    necessaryPremises(
        store,
        {"subject": "A", "predicate": REACH, "object": "C"},
        premiseIds,
        tenantId="default",
        agentId="default",
        ledger=InferenceLedger(store),
    )

    result = replayInferenceLedger(
        InferenceReplayRequest(agent_id="default", limit=10),
        {"role": "admin", "username": "root", "tenant_id": "default"},
    )

    report = result["data"]
    assert result["code"] == 0
    assert report["replayed"] == 1
    assert report["stable"] == 1
    assert report["drifted"] == 0


def testReplayEndpointIsAdminOnly(tmp_path, monkeypatch):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=False)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    with pytest.raises(HTTPException) as exc:
        replayInferenceLedger(
            InferenceReplayRequest(agent_id="default"),
            {"role": "user", "username": "alice"},
        )

    assert exc.value.status_code == 403
