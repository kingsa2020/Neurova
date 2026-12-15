# -*- coding: utf-8 -*-
"""O5 用现有本体标签 + 本地 embedding 生成原型候选（不再等外部标签源）。"""
from __future__ import annotations

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.label_codebook import (
    labelCodebookCandidates,
    loadLabeledEntities,
)
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


def testLoadLabeledEntitiesUsesTermLabelAsSemanticLabel(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "labels.db"))
    registry = OntologyTermRegistry(store)
    registry.register("Order", "concept", label="订单")
    key = store.upsertSubject("default", "订单A")
    registry.assignSubjectType(key, "Order")

    rows = loadLabeledEntities(store)

    assert rows == [{"entityKey": key, "text": "订单A", "label": "订单"}]
    store.close()


def testLabelCodebookAutoPromotesPureTypeClusters():
    entities = [
        {"entityKey": "e1", "text": "订单A", "label": "订单"},
        {"entityKey": "e2", "text": "订单B", "label": "订单"},
        {"entityKey": "e3", "text": "发票A", "label": "发票"},
        {"entityKey": "e4", "text": "发票B", "label": "发票"},
    ]
    vectors = [[0.0, 0.0], [0.1, 0.0], [10.0, 10.0], [10.1, 10.0]]

    report = labelCodebookCandidates(entities, vectors, k=2)

    assert report["entityCount"] == 4
    assert report["candidateCount"] == 2
    assert {candidate["suggestedLabel"] for candidate in report["candidates"]} == {
        "订单", "发票",
    }
    assert all(candidate["status"] == "auto_promoted" for candidate in report["candidates"])


def testClusterKeywordOverridesGenericTypeLabel():
    entities = [
        {"entityKey": "e1", "text": "上下文记忆A", "label": "concept"},
        {"entityKey": "e2", "text": "上下文记忆B", "label": "concept"},
        {"entityKey": "e3", "text": "订单履约A", "label": "concept"},
        {"entityKey": "e4", "text": "订单履约B", "label": "concept"},
    ]
    vectors = [[0.0, 0.0], [0.1, 0.0], [10.0, 10.0], [10.1, 10.0]]

    report = labelCodebookCandidates(entities, vectors, k=2)

    labels = {candidate["suggestedLabel"] for candidate in report["candidates"]}
    assert labels == {"上下文", "订单"}
    assert all(
        candidate["labelSource"] == "cluster-keyword"
        for candidate in report["candidates"]
    )


def testLabelCodebookCandidatesCarryMemberEntityKeys():
    entities = [
        {"entityKey": "e1", "text": "订单A", "label": "订单"},
        {"entityKey": "e2", "text": "订单B", "label": "订单"},
        {"entityKey": "e3", "text": "发票A", "label": "发票"},
        {"entityKey": "e4", "text": "发票B", "label": "发票"},
    ]
    vectors = [[0.0, 0.0], [0.1, 0.0], [10.0, 10.0], [10.1, 10.0]]

    report = labelCodebookCandidates(entities, vectors, k=2)

    members = {tuple(sorted(candidate["memberKeys"])) for candidate in report["candidates"]}
    assert members == {("e1", "e2"), ("e3", "e4")}
