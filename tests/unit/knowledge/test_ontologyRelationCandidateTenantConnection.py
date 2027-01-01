# -*- coding: utf-8 -*-
"""本体关系候选读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore


def test_relationCandidateReadsUseTenantConnection():
    assert "TenantConnection" in inspect.getsource(RelationCandidateStore.get)
    assert "TenantConnection" in inspect.getsource(RelationCandidateStore.list)
    assert "tenantSqlPredicate" in inspect.getsource(RelationCandidateStore.list)
    assert "tenant_sql_where" not in inspect.getsource(RelationCandidateStore.get)
    assert "tenant_sql_where" not in inspect.getsource(RelationCandidateStore.list)
    assert "self._store._conn.execute" not in inspect.getsource(RelationCandidateStore.get)
    assert "self._store._conn.execute" not in inspect.getsource(RelationCandidateStore.list)


def test_relationCandidateReadsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        registry = RelationCandidateStore(store)
        cid1 = registry.record("t1", "供应关系", sourceText="a")
        cid2 = registry.record("t2", "采购关系", sourceText="b")
        assert [r["candidate_id"] for r in registry.list(tenantId="t1")] == [cid1]
        assert registry.get(cid2, tenantId="t1") is None
        assert registry.get(cid1, tenantId="t1")["surface"] == "供应关系"
    finally:
        store.close()
