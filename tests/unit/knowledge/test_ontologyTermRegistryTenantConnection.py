# -*- coding: utf-8 -*-
"""本体术语注册表读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import datetime
import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


def test_termRegistryReadsUseTenantConnection():
    for fn in (
        OntologyTermRegistry.term,
        OntologyTermRegistry.terms,
        OntologyTermRegistry._descendantScan,
        OntologyTermRegistry.impactOf,
        OntologyTermRegistry.assertedTypesOf,
        OntologyTermRegistry.subjectType,
        OntologyTermRegistry.activeFactsForPredicate,
        OntologyTermRegistry.subjectKeysOfType,
        OntologyTermRegistry.dropTerm,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenantSqlPredicate" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "self._store._conn.execute" not in source, fn.__name__
    assignSource = inspect.getsource(OntologyTermRegistry.assignSubjectType)
    assert "TenantConnection" in assignSource
    assert "TenantQueryBuilder" in assignSource
    assert "self._store._conn.execute" not in assignSource


def test_currentFactWhereNamedMatchesLegacyClause():
    moment = datetime.datetime(2030, 1, 1, tzinfo=datetime.timezone.utc)
    legacyClause, legacyParams = KnowledgeFactStore.currentFactWhere("f", moment)
    namedClause, namedParams = KnowledgeFactStore.currentFactWhereNamed("f", moment)
    assert legacyParams == [namedParams["__factNowFrom"], namedParams["__factNowUntil"]]
    assert ":" in namedClause and "?" not in namedClause
    assert legacyClause.count("?") == 2


def test_termRegistryReadsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        registry = OntologyTermRegistry(store)
        registry.register("alphaParent", "concept", tenantId="alpha")
        registry.register("alphaChild", "concept", parentTermId="alphaParent", tenantId="alpha")
        registry.register("alphaRel", "relation", domain=["alphaParent"], tenantId="alpha")
        registry.register("betaParent", "concept", tenantId="beta")
        registry.register("betaChild", "concept", parentTermId="betaParent", tenantId="beta")
        registry.register("betaRel", "relation", domain=["betaParent"], tenantId="beta")

        assert registry.term("betaParent", tenantId="alpha") is None
        assert {t["term_id"] for t in registry.terms(tenantId="alpha")} >= {
            "alphaParent", "alphaChild", "alphaRel"
        }
        assert all(not t["term_id"].startswith("beta") for t in registry.terms(tenantId="alpha"))
        assert registry._descendantScan("alphaParent", tenantId="alpha")[0] == ["alphaChild"]

        keyA = store.upsertSubject("default", "订单A", tenantId="alpha")
        keyB = store.upsertSubject("default", "订单B", tenantId="beta")
        registry.assignSubjectType(keyA, "alphaParent", tenantId="alpha")
        registry.assignSubjectType(keyB, "betaParent", tenantId="beta")
        store.upsertFact("default", keyA, "alphaRel", "x", "alphaRel x 正文", tenantId="alpha")
        store.upsertFact("default", keyB, "betaRel", "y", "betaRel y 正文", tenantId="beta")

        assert registry.subjectType(keyA, tenantId="alpha") == "alphaParent"
        assert registry.subjectType(keyB, tenantId="alpha") is None
        try:
            registry.assignSubjectType(keyB, "alphaParent", tenantId="alpha")
            raise AssertionError("跨租户挂类型必须被拒")
        except LookupError:
            pass
        assert registry.subjectType(keyB, tenantId="beta") == "betaParent"
        assert registry.impactOf("alphaRel", tenantId="alpha")["fact_count"] == 1
        assert registry.impactOf("betaRel", tenantId="alpha")["fact_count"] == 0
        assert registry.assertedTypesOf("default", keyA, tenantId="alpha") == ["alphaParent"]
        assert [f["fact_id"] for f in registry.activeFactsForPredicate(
            "default", keyA, "alphaRel", tenantId="alpha")] == [
            store.upsertFact("default", keyA, "alphaRel", "x", "alphaRel x 正文",
                             tenantId="alpha")
        ]
        assert registry.activeFactsForPredicate(
            "default", keyB, "betaRel", tenantId="alpha") == []
        assert registry.subjectKeysOfType("default", ["alphaParent"], tenantId="alpha") == [keyA]
        assert registry.subjectKeysOfType("default", ["alphaParent"], tenantId="beta") == []
    finally:
        store.close()

def test_termRegistryRegisterUsesTenantConnection():
    source = inspect.getsource(OntologyTermRegistry.register)
    assert "TenantConnection" in source
    assert "tenant_sql_where" not in source
    assert "self._store._conn.execute" not in source
    assert ":__tenantScope" in source
    assert "TenantQueryBuilder" in source


def test_termRegistryRegisterInverseStaysWithinTenant():
    store = KnowledgeFactStore(":memory:")
    try:
        registry = OntologyTermRegistry(store)
        registry.register("parent", "relation", tenantId="t1")
        registry.register("child", "relation", inverseOf="parent", tenantId="t1")
        registry.register("parent", "relation", tenantId="t2")
        registry.register("child", "relation", tenantId="t2")
        assert registry.term("parent", tenantId="t1")["inverse_of"] == "child"
        assert registry.term("parent", tenantId="t2")["inverse_of"] == ""
        assert registry.term("child", tenantId="t1")["inverse_of"] == "parent"
        assert registry.term("child", tenantId="t2")["inverse_of"] == ""
    finally:
        store.close()
