# -*- coding: utf-8 -*-
"""AH-13 批 4：TKG 请求级租户作用域（读写不串租户）。"""

from __future__ import annotations

from neurova.cognitive_layers.memory_layer.manager_scope import MemoryScopeMixin
from neurova.cognitive_layers.memory_layer.modules.tkg_module import TKGModule
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_tkg_tenant"


class _Scope(MemoryScopeMixin):
    _neuser_id = "default"
    _user_id = "default"


def _seed(store):
    for tenant, obj in (("tenant_a", "上海"), ("tenant_b", "北京")):
        key = store.upsertSubject(AGENT, "甲", tenantId=tenant)
        store.upsertFact(AGENT, key, "located_in", obj,
                         "甲位于%s" % obj, tenantId=tenant)


def test_tkgQueryUsesRequestTenant():
    store = KnowledgeFactStore(":memory:")
    try:
        _seed(store)
        module = TKGModule(factStore=store)
        module.bindAgent(AGENT)
        scopeA, scopeB = _Scope(), _Scope()
        scopeA.set_request_scope(tenantId="tenant_a")
        assert [f["object"] for f in module.query_facts(subject="甲")] == ["上海"]
        scopeB.set_request_scope(tenantId="tenant_b")
        assert [f["object"] for f in module.query_facts(subject="甲")] == ["北京"]
    finally:
        store.close()


def test_tkgAddFactLandsInRequestTenant():
    store = KnowledgeFactStore(":memory:")
    try:
        module = TKGModule(factStore=store)
        module.bindAgent(AGENT)
        scope = _Scope()
        scope.set_request_scope(tenantId="tenant_b")
        factId = module.add_fact("乙", "located_in", "北京",
                                 statementText="乙位于北京")
        row = store.fact(factId)
        assert row["tenant_id"] == "tenant_b"
    finally:
        store.close()