# -*- coding: utf-8 -*-
"""UO-3：来源范围继承与事实读面裁剪（P1）——红灯测试。"""

from __future__ import annotations

import pytest

from neurova.knowledge.enterprise.registry import EnterpriseIngestor
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.read_surface import FactSurface, FactSurfaceConfig
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    yield s
    s.close()


@pytest.fixture
def ingestor(store):
    registry = OntologyTermRegistry(store)
    registry.registerMany([
        {"termId": "Order", "kind": "concept"},
        {"termId": "has_status", "kind": "relation", "domain": ["Order"]},
    ])
    return EnterpriseIngestor(store, registry=registry)


def _descriptor(**overrides):
    descriptor = {
        "sourceId": "erp_prod", "tenantId": "default", "sourceType": "sql",
        "columns": ["order_id", "status"], "logicalTable": "orders",
        "subject": {"template": "order:{order_id}"},
        "predicate": {"termId": "has_status"},
        "object": {"column": "status", "kind": "column"},
        "qualifiers": {}, "enabled": True, "agentId": "agent-a",
    }
    descriptor.update(overrides)
    return descriptor


class TestIngestInheritsSourceScope:
    def testDescriptorCategoryLandsOnFacts(self, store, ingestor):
        result = ingestor.ingestBatch(
            _descriptor(category="finance"),
            [{"order_id": "42", "status": "open"}],
        )
        assert result["admitted"] == 1, result
        row = store.searchableFacts(agentId="agent-a")[0]
        stored = store.fact(row["fact_id"])
        assert stored["category"] == "finance"
        assert stored["agent_id"] == "agent-a"
        assert stored["tenant_id"] == "default"

    def testDescriptorCategoryMustBeString(self):
        from neurova.knowledge.enterprise.schema_mapping import MappingError, validateDescriptor

        with pytest.raises(MappingError, match="category"):
            validateDescriptor(_descriptor(category=123), None)


class TestFactSurfaceCategoryFilter:
    def _seed(self, store):
        subjectA = store.upsertSubject("agent-a", "客户甲")
        store.upsertFact(
            "agent-a", subjectA, "has_status", "高", "流失率 高：财务口径",
            category="finance", tenantId="default",
        )
        subjectB = store.upsertSubject("agent-a", "客户乙")
        store.upsertFact(
            "agent-a", subjectB, "has_status", "中", "流失率 中：人事口径",
            category="hr", tenantId="default",
        )

    def testAllowedCategoriesFiltersBeforeRanking(self, store):
        self._seed(store)
        surface = FactSurface(store, FactSurfaceConfig(enabled=True))
        finance = surface.search("流失率", limit=10, agentId="agent-a",
                                 tenantId="default", allowedCategories=["finance"])
        assert len(finance) == 1
        assert finance[0]["content"] == "流失率 高：财务口径"

        empty = surface.search("流失率", limit=10, agentId="agent-a",
                               tenantId="default", allowedCategories=[])
        assert empty == []

        unrestricted = surface.search("流失率", limit=10, agentId="agent-a",
                                      tenantId="default")
        assert len(unrestricted) == 2
