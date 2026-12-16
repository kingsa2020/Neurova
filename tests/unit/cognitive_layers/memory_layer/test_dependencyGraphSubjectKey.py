# -*- coding: utf-8 -*-
"""V15：dependency_graph 实体可选绑定 knowledge subject_key（显式映射，不自动建主体）。"""
from __future__ import annotations

from neurova.cognitive_layers.memory_layer.dependency_graph import (
    DependencyGraph,
    EntityNode,
)

SCOPE = ("default", "default", "default", "direct")


def testEntitySubjectKeyPersistsAndQueriesByKey(tmp_path):
    dbPath = str(tmp_path / "dg.db")
    graph = DependencyGraph(dbPath)
    entity = EntityNode(
        id="e1", name="订单", entity_type="concept", subject_key="tenant:subject-1",
    )

    assert graph.add_entity(entity) is True
    assert graph.bindSubjectKey("e1", "tenant:subject-1") is True

    reopened = DependencyGraph(dbPath)
    loaded = reopened.get_entity("e1")
    assert loaded is not None
    assert loaded.subject_key == "tenant:subject-1"
    assert [item.id for item in reopened.entitiesBySubjectKey("tenant:subject-1")] == ["e1"]
    assert reopened.entitiesBySubjectKey("tenant:subject-1", scope=SCOPE) == [loaded]
    assert reopened.entitiesBySubjectKey("tenant:subject-1", scope=("other", "u", "u", "direct")) == []


def testBindSubjectKeyRejectsConflictingMapping(tmp_path):
    graph = DependencyGraph(str(tmp_path / "dg.db"))
    graph.add_entity(EntityNode(id="e1", name="订单", entity_type="concept"))

    assert graph.bindSubjectKey("e1", "tenant:subject-1") is True
    assert graph.bindSubjectKey("e1", "tenant:subject-2") is False
    assert graph.get_entity("e1").subject_key == "tenant:subject-1"
    assert graph.bindSubjectKey("missing", "tenant:subject-1") is False


def testNormalizationRefusesDistinctSubjectKeys(tmp_path):
    graph = DependencyGraph(str(tmp_path / "dg.db"))
    first = EntityNode(
        id="e1", name="客户", entity_type="concept", subject_key="tenant:s1",
    )
    second = EntityNode(
        id="e2", name="客户", entity_type="concept", subject_key="tenant:s2",
    )

    assert graph.add_entity(first) is True
    assert graph.add_entity(second) is False
    assert graph.get_entity("e1").subject_key == "tenant:s1"
    assert graph.entitiesBySubjectKey("tenant:s1")[0].id == "e1"


def testNormalizationCarriesIncomingSubjectKeyToCanonical(tmp_path):
    graph = DependencyGraph(str(tmp_path / "dg.db"))
    graph.add_entity(EntityNode(id="e1", name="客户", entity_type="concept"))
    graph.add_entity(EntityNode(
        id="e2", name="客户", entity_type="concept", subject_key="tenant:s1",
    ))

    canonical = next(
        entity for entity in graph.entities.values() if entity.name == "客户"
    )
    assert canonical.subject_key == "tenant:s1"
    assert graph.entitiesBySubjectKey("tenant:s1") == [canonical]
