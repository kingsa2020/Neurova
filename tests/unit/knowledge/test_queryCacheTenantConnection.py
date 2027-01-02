# -*- coding: utf-8 -*-
"""SPARQL 投影缓存指纹/水印 SQL 走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import query_cache


def test_queryCacheSqlSitesUseTenantConnection():
    for fn in (query_cache.termsFingerprint, query_cache.factsWatermark):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenantSqlPredicate" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "store._conn.execute" not in source, fn.__name__


def test_queryCacheFingerprintsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

        registry = OntologyTermRegistry(store)
        initialT1 = query_cache.termsFingerprint(store, "t1")
        initialT2 = query_cache.termsFingerprint(store, "t2")
        registry.register("term_t1", "concept", tenantId="t1")
        assert query_cache.termsFingerprint(store, "t1") != initialT1
        assert query_cache.termsFingerprint(store, "t2") == initialT2

        keyT1 = store.upsertSubject("default", "订单W1", tenantId="t1")
        keyT2 = store.upsertSubject("default", "订单W2", tenantId="t2")
        beforeT1 = query_cache.factsWatermark(store, "t1", "default")
        store.upsertFact("default", keyT2, "has_name", "乙", "has_name 乙 正文",
                         tenantId="t2")
        assert query_cache.factsWatermark(store, "t1", "default") == beforeT1
        store.upsertFact("default", keyT1, "has_name", "甲", "has_name 甲 正文",
                         tenantId="t1")
        assert query_cache.factsWatermark(store, "t1", "default") != beforeT1
    finally:
        store.close()