# -*- coding: utf-8 -*-
"""O5 候选队列：持久化入队、幂等、显式审批/拒绝。"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.prototype_queue import (
    approveQueuedCandidate,
    approvedPrototypeUsage,
    enqueueCandidates,
    enqueueFromCodebook,
    loadQueue,
    rejectQueuedCandidate,
)
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture
def registry(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "queue.db"))
    yield OntologyTermRegistry(store)
    store.close()


def _candidates():
    return [
        {"code": 0, "suggestedLabel": "Order", "support": 2,
         "purity": 1.0, "status": "auto_promoted"},
        {"code": 1, "suggestedLabel": "Invoice", "support": 1,
         "purity": 1.0, "status": "pending"},
    ]


def testEnqueueFromCodebookAutoPromotes(tmp_path):
    path = tmp_path / "from_codebook.jsonl"
    vectors = [[0.0, 0.0], [0.1, 0.0], [10.0, 10.0], [10.1, 10.0]]

    rows = enqueueFromCodebook(
        path, vectors, ["Order", "Order", "Invoice", "Invoice"], k=2
    )

    assert len(rows) == 2
    assert {row["status"] for row in rows} == {"auto_promoted"}
    assert {row["suggestedLabel"] for row in rows} == {"Order", "Invoice"}


def testEnqueueIsIdempotent(tmp_path):
    path = tmp_path / "queue.jsonl"

    first = enqueueCandidates(path, _candidates())
    second = enqueueCandidates(path, _candidates())

    assert len(first) == 2
    assert second == []
    assert len(loadQueue(path)) == 2


def testApproveWritesOntologyAndUpdatesQueue(tmp_path, registry):
    path = tmp_path / "queue.jsonl"
    enqueueCandidates(path, _candidates())
    candidateId = loadQueue(path)[0]["candidateId"]

    receipt = approveQueuedCandidate(
        registry, path, candidateId, approvedBy="calibrator"
    )

    assert receipt["status"] == "approved"
    assert registry.term("Order")["kind"] == "concept"
    row = next(item for item in loadQueue(path) if item["candidateId"] == candidateId)
    assert row["status"] == "approved"
    assert row["termId"] == "Order", "批准必须把 termId 回写队列"


def testApprovedPrototypeUsageCountsSubjectTypes(tmp_path, registry):
    path = tmp_path / "usage.jsonl"
    enqueueCandidates(path, _candidates())
    candidateId = loadQueue(path)[0]["candidateId"]
    approveQueuedCandidate(registry, path, candidateId, approvedBy="calibrator")
    store = registry._store
    key = store.upsertSubject("default", "订单X")
    registry.assignSubjectType(key, "Order")

    rows = approvedPrototypeUsage(store, path)

    order = next(row for row in rows if row["termId"] == "Order")
    assert order["subjectTypes"] == 1
    assert order["predicateFacts"] == 0


def testRejectDoesNotWriteOntology(tmp_path, registry):
    path = tmp_path / "queue.jsonl"
    enqueueCandidates(path, _candidates())
    candidateId = loadQueue(path)[1]["candidateId"]

    receipt = rejectQueuedCandidate(path, candidateId, rejectedBy="calibrator")

    assert receipt["status"] == "rejected"
    assert registry.term("Invoice") is None


def testEnqueueCreatesMissingParentDirectory(tmp_path):
    path = tmp_path / "nested" / "queue.jsonl"

    inserted = enqueueCandidates(path, [{
        "code": 0, "suggestedLabel": "订单", "support": 2,
        "purity": 1.0, "status": "auto_promoted",
    }])

    assert len(inserted) == 1
    assert path.exists()


def testApproveBindsClusterSubjectsToPrototypeTerm(tmp_path, registry):
    path = tmp_path / "bind.jsonl"
    keyA = registry._store.upsertSubject("default", "订单甲")
    keyB = registry._store.upsertSubject("default", "订单乙")
    enqueueCandidates(path, [{
        "code": 0, "suggestedLabel": "Order", "support": 2,
        "purity": 1.0, "status": "auto_promoted",
        "memberKeys": [keyA, keyB],
    }])
    candidateId = loadQueue(path)[0]["candidateId"]

    receipt = approveQueuedCandidate(
        registry, path, candidateId, approvedBy="calibrator")

    assert receipt["boundSubjects"] == 2
    row = next(item for item in loadQueue(path) if item["candidateId"] == candidateId)
    assert set(row["memberKeys"]) == {keyA, keyB}
    types = {
        registry._store.subjectFor(key)["type_term_id"]
        for key in (keyA, keyB)
    }
    assert types == {"Order"}
    usage = approvedPrototypeUsage(registry._store, path)
    order = next(item for item in usage if item["termId"] == "Order")
    assert order["subjectTypes"] == 2
