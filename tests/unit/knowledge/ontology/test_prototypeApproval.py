# -*- coding: utf-8 -*-
"""O5 原型审批桥：候选经显式审批才写 ontology 术语。"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.prototype_approval import approvePrototype
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture
def registry(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "prototype.db"))
    yield OntologyTermRegistry(store)
    store.close()


def testApprovePrototypeRegistersConcept(registry):
    candidate = {
        "code": 0, "suggestedLabel": "Order", "support": 2,
        "purity": 1.0, "status": "auto_promoted",
    }

    receipt = approvePrototype(registry, candidate, approvedBy="calibrator")

    assert receipt["status"] == "approved"
    assert receipt["termId"] == "Order"
    assert receipt["approvedBy"] == "calibrator"
    term = registry.term("Order")
    assert term is not None and term["kind"] == "concept"


def testApprovePrototypeRejectsUnknownKind(registry):
    with pytest.raises(ValueError, match="kind"):
        approvePrototype(
            registry, {"suggestedLabel": "Order"}, kind="entity"
        )


def testApprovePrototypeRejectsEmptyLabel(registry):
    with pytest.raises(ValueError, match="label"):
        approvePrototype(registry, {"suggestedLabel": "  "})
