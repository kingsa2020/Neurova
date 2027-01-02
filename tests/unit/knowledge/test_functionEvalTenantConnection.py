# -*- coding: utf-8 -*-
"""function_eval 选择器 SQL 走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.function_eval import makeSelectorRunner


def test_functionEvalSqlSitesUseTenantConnection():
    source = inspect.getsource(makeSelectorRunner)
    assert "TenantConnection" in source
    assert "tenantSqlPredicate" in source
    assert "tenant_sql_where" not in source
    assert "._conn.execute" not in source
    assert "currentFactWhereNamed" in source


def test_selectorRunnerIsTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        keyT1 = store.upsertSubject("a1", "订单F1", tenantId="t1")
        store.upsertFact("a1", keyT1, "amount", "5", "amount 5 正文", tenantId="t1")
        keyT2 = store.upsertSubject("a1", "订单F2", tenantId="t2")
        store.upsertFact("a1", keyT2, "amount", "9", "amount 9 正文", tenantId="t2")
        run = makeSelectorRunner(store, "a1", "t1")
        result = run({"predicate": "amount"}, {})
        assert result.matchedCount == 1
        assert result.values == [5.0]
        filtered = run({"predicate": "amount",
                        "qualifierFilter": {"subject_key": "订单F1"}}, {})
        assert filtered.matchedCount == 1
        assert filtered.values == [5.0]
    finally:
        store.close()