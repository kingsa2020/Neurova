# -*- coding: utf-8 -*-
"""本体状态机注册表读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


def test_stateMachineRegistryReadsUseTenantConnection():
    assert "TenantConnection" in inspect.getsource(StateMachineRegistry.get)
    assert "TenantConnection" in inspect.getsource(StateMachineRegistry.list)
    assert "tenantSqlPredicate" in inspect.getsource(StateMachineRegistry.list)
    assert "tenant_sql_where" not in inspect.getsource(StateMachineRegistry.get)
    assert "tenant_sql_where" not in inspect.getsource(StateMachineRegistry.list)
    assert "self._store._conn.execute" not in inspect.getsource(StateMachineRegistry.get)
    assert "self._store._conn.execute" not in inspect.getsource(StateMachineRegistry.list)


def test_stateMachineRegistryReadsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        terms = OntologyTermRegistry(store)
        terms.register("order", "concept", tenantId="t1")
        terms.register("invoice", "concept", tenantId="t2")
        registry = StateMachineRegistry(store)
        registry.register("order", tenantId="t1", states=["new", "paid"],
                          initialState="new")
        registry.register("invoice", tenantId="t2", states=["draft", "paid"],
                          initialState="draft")
        assert [m["term_id"] for m in registry.list(tenantId="t1")] == ["order"]
        assert registry.get("invoice", tenantId="t1") is None
        assert registry.get("order", tenantId="t1")["states"] == ["new", "paid"]
    finally:
        store.close()
