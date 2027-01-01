# -*- coding: utf-8 -*-
"""本体形状注册表读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.shapes import ShapeRegistry


def test_shapeRegistryReadsUseTenantConnection():
    assert "TenantConnection" in inspect.getsource(ShapeRegistry.list)
    assert "TenantConnection" in inspect.getsource(ShapeRegistry.get)
    assert "tenantSqlPredicate" in inspect.getsource(ShapeRegistry.list)
    assert "tenant_sql_where" not in inspect.getsource(ShapeRegistry.list)
    assert "tenant_sql_where" not in inspect.getsource(ShapeRegistry.get)
    assert "self._store._conn.execute" not in inspect.getsource(ShapeRegistry.list)
    assert "self._store._conn.execute" not in inspect.getsource(ShapeRegistry.get)


def test_shapeRegistryReadsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        registry = ShapeRegistry(store)
        registry.register("t1", "shape_t1", "concept", "class", {"class": "Order"},
                          pathJson={"predicate": "pred.a"}, severity="violation", enabled=True)
        registry.register("t2", "shape_t2", "concept", "class", {"class": "Invoice"},
                          pathJson={"predicate": "pred.b"}, severity="violation", enabled=True)
        assert [s["shape_id"] for s in registry.list(tenantId="t1")] == ["shape_t1"]
        assert registry.get("shape_t2", tenantId="t1") is None
        assert registry.get("shape_t1", tenantId="t1")["target_kind"] == "concept"
        assert registry.list(tenantId="t1", enabledOnly=True) == [registry.get("shape_t1", tenantId="t1")]
    finally:
        store.close()
