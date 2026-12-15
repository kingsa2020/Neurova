# -*- coding: utf-8 -*-
"""O5 候选队列 API：读队列/审批/拒绝（admin 门）。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from neurova.api.endpoints.knowledge_observability import (
    approvePrototypeCandidate,
    getPrototypeUsage,
    listPrototypeCandidates,
    rejectPrototypeCandidate,
    runLabelCodebook,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.prototype_queue import enqueueCandidates, loadQueue


@pytest.fixture
def queuePath(tmp_path, monkeypatch):
    path = tmp_path / "prototype_queue.jsonl"
    monkeypatch.setattr(
        "neurova.api.endpoints.knowledge_observability._prototypeQueuePath",
        lambda: str(path),
    )
    enqueueCandidates(path, [
        {"code": 0, "suggestedLabel": "Order", "support": 2,
         "purity": 1.0, "status": "auto_promoted"},
        {"code": 1, "suggestedLabel": "Invoice", "support": 1,
         "purity": 1.0, "status": "pending"},
    ])
    return path


def testListPrototypeCandidates(queuePath):
    result = asyncio.run(listPrototypeCandidates({"role": "admin"}))
    assert result["data"]["count"] == 2
    assert {item["suggestedLabel"] for item in result["data"]["items"]} == {
        "Order", "Invoice",
    }


def testApprovePrototypeCandidateWritesOntology(queuePath, tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "api.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )
    candidateId = loadQueue(queuePath)[0]["candidateId"]

    receipt = asyncio.run(
        approvePrototypeCandidate(
            candidateId,
            {"role": "admin", "username": "calibrator"},
            kind="concept",
        )
    )

    assert receipt["data"]["status"] == "approved"
    assert store.subjectFor  # schema alive
    row = next(item for item in loadQueue(queuePath) if item["candidateId"] == candidateId)
    assert row["status"] == "approved"
    store.close()


def testRejectPrototypeCandidate(queuePath):
    candidateId = loadQueue(queuePath)[1]["candidateId"]

    receipt = asyncio.run(
        rejectPrototypeCandidate(
            candidateId,
            {"role": "admin", "username": "calibrator"},
        )
    )

    assert receipt["data"]["status"] == "rejected"


def testPrototypeUsageEndpointCountsReferences(queuePath, tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "usage_api.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    registry = OntologyTermRegistry(store)
    candidateId = loadQueue(queuePath)[0]["candidateId"]
    asyncio.run(approvePrototypeCandidate(
        candidateId, {"role": "admin", "username": "calibrator"}, kind="concept"))
    key = store.upsertSubject("default", "订单Y")
    registry.assignSubjectType(key, "Order")

    result = asyncio.run(getPrototypeUsage(
        {"role": "admin", "tenant_id": "default"}))
    order = next(row for row in result["data"]["items"] if row["termId"] == "Order")

    assert order["subjectTypes"] == 1
    store.close()


def testLabelCodebookRunIsOperationalOnEmptyStore(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "empty_codebook.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )

    result = asyncio.run(runLabelCodebook(
        {"role": "admin", "tenant_id": "default"}, 8))

    assert result["data"]["entityCount"] == 0
    assert result["data"]["candidateCount"] == 0
    store.close()


def testCandidateQueueRequiresAdmin(queuePath):
    with pytest.raises(HTTPException):
        asyncio.run(listPrototypeCandidates({"role": "user"}))
