# -*- coding: utf-8 -*-
"""O5 候选队列：持久化入队、幂等、显式审批/拒绝。"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.prototype_queue import (
    approveQueuedCandidate,
    enqueueCandidates,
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


def testRejectDoesNotWriteOntology(tmp_path, registry):
    path = tmp_path / "queue.jsonl"
    enqueueCandidates(path, _candidates())
    candidateId = loadQueue(path)[1]["candidateId"]

    receipt = rejectQueuedCandidate(path, candidateId, rejectedBy="calibrator")

    assert receipt["status"] == "rejected"
    assert registry.term("Invoice") is None
