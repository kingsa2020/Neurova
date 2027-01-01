# -*- coding: utf-8 -*-
"""本体动作注册表读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.core.tenant_scope import tenantSqlPredicate
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.action_registry import ActionRegistry


def test_actionRegistryReadsUseTenantConnection():
    assert "TenantConnection" in inspect.getsource(ActionRegistry.action)
    assert "TenantConnection" in inspect.getsource(ActionRegistry.list)
    assert "tenantSqlPredicate" in inspect.getsource(ActionRegistry.list)
    assert "tenant_sql_where" not in inspect.getsource(ActionRegistry.action)
    assert "tenant_sql_where" not in inspect.getsource(ActionRegistry.list)
    assert "self._store._conn.execute" not in inspect.getsource(ActionRegistry.action)
    assert "self._store._conn.execute" not in inspect.getsource(ActionRegistry.list)
    assert tenantSqlPredicate("a") == "a.tenant_id = :__tenantScope"


def test_actionRegistryReadsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        registry = ActionRegistry(store)
        registry.upsert("act_t1", label="T1", boundTool="builtin:exec", tenantId="t1")
        registry.upsert("act_t2", label="T2", boundTool="builtin:exec", tenantId="t2")
        assert [r["action_id"] for r in registry.list(tenantId="t1")] == ["act_t1"]
        assert registry.action("act_t2", tenantId="t1") is None
        assert registry.action("act_t1", tenantId="t1")["label"] == "T1"
        assert registry.list(tenantId="t1", riskTier="high") == []
    finally:
        store.close()
