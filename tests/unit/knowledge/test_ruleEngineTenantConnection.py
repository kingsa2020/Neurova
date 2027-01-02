# -*- coding: utf-8 -*-
"""RuleEngine 登记/读取/删除 SQL 批次走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine


def test_ruleRegistrySqlSitesUseTenantConnection():
    for fn in (
        ForwardChainingEngine.registerRule,
        ForwardChainingEngine.rule,
        ForwardChainingEngine.rules,
        ForwardChainingEngine.ensureRuleSeeds,
        ForwardChainingEngine.dropRule,
        ForwardChainingEngine._fireConditionClassAcrossAgents,
        ForwardChainingEngine._fireAllAgents,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenantSqlPredicate" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "._conn.execute" not in source, fn.__name__
    dropSource = inspect.getsource(ForwardChainingEngine._dropRule)
    assert "TenantConnection" in dropSource
    assert "TenantQueryBuilder" in dropSource
    assert "._conn.execute" not in dropSource
    assert ":__tenantScope" in inspect.getsource(ForwardChainingEngine.registerRule)
    assert "currentFactWhereNamed" in inspect.getsource(
        ForwardChainingEngine._fireConditionClassAcrossAgents)
    assert "queryReadOnly" not in inspect.getsource(ForwardChainingEngine._fireAllAgents)


def test_ruleRegistryIsTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        engine = ForwardChainingEngine(store)
        body = [{"atom": "is_a", "subject": "X", "object": "Y"},
                {"atom": "is_a", "subject": "Y", "object": "Z"}]
        engine.registerRule("r_t1", "is_a", body, tenantId="t1", recordChange=False)
        engine.registerRule("r_t2", "is_a", body, tenantId="t2", recordChange=False)
        assert [r["rule_id"] for r in engine.rules(tenantId="t1")] == ["r_t1"]
        assert engine.rule("r_t2", tenantId="t1") is None
        assert engine.rule("r_t1", tenantId="t1")["head_predicate"] == "is_a"
        try:
            engine.dropRule("r_t2", tenantId="t1")
            raise AssertionError("跨租户删除规则必须未登记")
        except LookupError:
            pass
        engine.dropRule("r_t1", tenantId="t1")
        assert engine.rules(tenantId="t1") == []
        assert [r["rule_id"] for r in engine.rules(tenantId="t2")] == ["r_t2"]
    finally:
        store.close()

def test_ruleEngineEvaluationSqlSitesUseTenantConnection():
    for fn in (
        ForwardChainingEngine._alphaHasMatches,
        ForwardChainingEngine._fireRule,
        ForwardChainingEngine._relayChainQuery,
        ForwardChainingEngine._negatedHolds,
        ForwardChainingEngine._fireConjunction,
        ForwardChainingEngine._negatedConstHolds,
        ForwardChainingEngine._negatedFactExists,
        ForwardChainingEngine._fireInverse,
        ForwardChainingEngine._activeConclusionsOfRule,
        ForwardChainingEngine.transitiveClosure,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source or "tenantSqlPredicate" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "._conn.execute" not in source, fn.__name__
    for fn in (
        ForwardChainingEngine._alphaHasMatches,
        ForwardChainingEngine._fireRule,
        ForwardChainingEngine._negatedHolds,
        ForwardChainingEngine._fireConjunction,
        ForwardChainingEngine._negatedConstHolds,
        ForwardChainingEngine._negatedFactExists,
        ForwardChainingEngine._fireInverse,
        ForwardChainingEngine._activeConclusionsOfRule,
        ForwardChainingEngine.transitiveClosure,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenantSqlPredicate" in source, fn.__name__
    relaySource = inspect.getsource(ForwardChainingEngine._relayChainQuery)
    assert "tenantSqlPredicate" in relaySource
    assert "currentFactWhereNamed" in relaySource


def test_ruleEngineEvaluationHonorsTenantIsolation():
    store = KnowledgeFactStore(":memory:")
    try:
        engine = ForwardChainingEngine(store)
        key = store.upsertSubject("a1", "订单R1", tenantId="t1")
        store.upsertFact("a1", key, "is_a", "Order", "is_a Order 正文", tenantId="t1")
        body = [{"atom": "is_a", "subject": "X", "object": "Y"},
                {"atom": "is_a", "subject": "Y", "object": "Z"}]
        rule = {"rule_id": "r_eval", "head_predicate": "is_a", "body": body,
                "shape": "relay", "enabled": True, "depends_on": ["is_a"]}
        assert engine.transitiveClosure("a1", "is_a", tenantId="t1") == [(key, "Order")]
        assert engine.transitiveClosure("a1", "is_a", tenantId="t2") == []
    finally:
        store.close()
