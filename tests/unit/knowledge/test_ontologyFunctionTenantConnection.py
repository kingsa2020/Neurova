# -*- coding: utf-8 -*-
"""本体函数注册表读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.function_registry import FunctionRegistry
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


def test_functionRegistryReadsUseTenantConnection():
    assert "TenantConnection" in inspect.getsource(FunctionRegistry.get)
    assert "TenantConnection" in inspect.getsource(FunctionRegistry.list)
    assert "tenantSqlPredicate" in inspect.getsource(FunctionRegistry.list)
    assert "tenant_sql_where" not in inspect.getsource(FunctionRegistry.get)
    assert "tenant_sql_where" not in inspect.getsource(FunctionRegistry.list)
    assert "self._store._conn.execute" not in inspect.getsource(FunctionRegistry.get)
    assert "self._store._conn.execute" not in inspect.getsource(FunctionRegistry.list)


def test_functionRegistryReadsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        terms = OntologyTermRegistry(store)
        terms.register("stock_level", "relation")
        terms.register("stores", "relation", domain=["warehouse"])
        terms.register("warehouse", "concept")
        registry = FunctionRegistry(store)
        registry.register(
            functionId="f1",
            exprText='count(facts("stores"))',
            outputPredicate="stock_level",
        )
        assert registry.get("f1", tenantId="default")["function_id"] == "f1"
        assert registry.get("f1", tenantId="other") is None
        assert [r["function_id"] for r in registry.list(tenantId="default")] == ["f1"]
        assert registry.list(tenantId="other") == []
    finally:
        store.close()
