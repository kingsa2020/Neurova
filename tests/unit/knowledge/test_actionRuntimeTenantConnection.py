# -*- coding: utf-8 -*-
"""action_runtime 前置条件/状态读回 SQL 走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.action_runtime import (
    ActionPreconditionError,
    evaluatePrecondition,
    executeAction,
)


def test_actionRuntimeSqlSitesUseTenantConnection():
    preSource = inspect.getsource(evaluatePrecondition)
    assert "TenantConnection" in preSource
    assert "tenantSqlPredicate" in preSource
    assert "tenant_sql_where" not in preSource
    assert "store._conn.execute" not in preSource
    execSource = inspect.getsource(executeAction)
    assert "TenantConnection" in execSource
    assert "tenantSqlPredicate" in execSource
    assert "currentFactWhereNamed" in execSource
    assert "tenant_sql_where" not in execSource
    assert "store._conn.execute" not in execSource


def test_actionPreconditionIsTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        key = store.upsertSubject("a1", "订单A1", tenantId="t1")
        store.upsertFact("a1", key, "has_state", "paid", "has_state paid 正文",
                         tenantId="t1")
        action = {"action_id": "act1", "precondition": {
            "facts": [{"predicate": "has_state", "subjectParam": "order",
                       "op": "exists"}],
        }}
        evaluatePrecondition(action, {"order": "订单A1"}, store, "a1", "t1")
        try:
            evaluatePrecondition(action, {"order": "订单A1"}, store, "a1", "t2")
            raise AssertionError("跨租户前置条件不应命中他租户事实")
        except ActionPreconditionError:
            pass
    finally:
        store.close()