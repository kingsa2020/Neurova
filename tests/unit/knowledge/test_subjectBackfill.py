# -*- coding: utf-8 -*-
"""V15 历史实体回填：唯一名称/别名匹配已有 knowledge_subject，不新建主体。"""
from __future__ import annotations

from neurova.cognitive_layers.memory_layer.dependency_graph import (
    DependencyGraph,
    EntityNode,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.source_entity_adapter import (
    backfillGraphSubjectKeys,
)


def _setup(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "knowledge.db"))
    orderKey = store.upsertSubject("default", "订单")
    customerKey = store.upsertSubject("default", "客户")
    store.attachAlias("default", customerKey, "客户档案")
    graph = DependencyGraph(str(tmp_path / "graph.db"))
    graph.add_entity(EntityNode(id="e1", name="订单", entity_type="concept"))
    graph.add_entity(EntityNode(id="e2", name="客户档案", entity_type="concept"))
    graph.add_entity(EntityNode(id="e3", name="未知实体", entity_type="concept"))
    graph.add_entity(EntityNode(
        id="e4", name="发票", entity_type="concept", subject_key="manual:keep",
    ))
    return store, graph, orderKey, customerKey


def testBackfillBindsUniqueMatchesAndLeavesOthersUntouched(tmp_path):
    store, graph, orderKey, customerKey = _setup(tmp_path)

    report = backfillGraphSubjectKeys(
        graph, store, agentId="default", tenantId="default",
    )

    assert report["scanned"] == 4
    assert report["bound"] == 2
    assert report["noMatch"] == 1
    assert report["alreadyBound"] == 1
    assert graph.get_entity("e1").subject_key == orderKey
    assert graph.get_entity("e2").subject_key == customerKey
    assert graph.get_entity("e3").subject_key == ""
    assert graph.get_entity("e4").subject_key == "manual:keep"
    assert store.subjectCount() == 2  # 回填不新建主体


def testBackfillDryRunDoesNotPersist(tmp_path):
    store, graph, _orderKey, _customerKey = _setup(tmp_path)

    report = backfillGraphSubjectKeys(
        graph, store, agentId="default", tenantId="default", dryRun=True,
    )

    assert report["matched"] == 2
    assert report["bound"] == 0
    assert report["wouldBind"] == 2
    assert graph.get_entity("e1").subject_key == ""
    assert graph.get_entity("e2").subject_key == ""

    persisted = backfillGraphSubjectKeys(
        graph, store, agentId="default", tenantId="default",
    )
    assert persisted["bound"] == 2
    reopened = DependencyGraph(str(tmp_path / "graph.db"))
    assert reopened.get_entity("e1").subject_key
    assert reopened.get_entity("e2").subject_key


def testBackfillSkipsAmbiguousLabels(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "knowledge.db"))
    first = store.upsertSubject("default", "苹果")
    second = store.upsertSubject("default", "苹果公司")
    store.attachAlias("default", second, "苹果")
    graph = DependencyGraph()
    graph.add_entity(EntityNode(id="e1", name="苹果", entity_type="concept"))

    report = backfillGraphSubjectKeys(
        graph, store, agentId="default", tenantId="default",
    )

    assert report["ambiguous"] == 1
    assert report["bound"] == 0
    assert graph.get_entity("e1").subject_key == ""
    assert first != second
