# -*- coding: utf-8 -*-
"""gap_mining 与 prototype_queue 的只读 SQL 走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.ontology import gap_mining, prototype_queue


def test_gapMiningSqlSitesUseTenantConnection():
    for fn in (
        gap_mining._relationTerms,
        gap_mining._ruleTransitivePredicates,
        gap_mining._activeFacts,
        gap_mining._subjects,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenantSqlPredicate" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "queryReadOnly" not in source, fn.__name__


def test_prototypeUsageSqlSitesUseTenantConnection():
    source = inspect.getsource(prototype_queue.approvedPrototypeUsage)
    assert "TenantConnection" in source
    assert "tenantSqlPredicate" in source
    assert "queryReadOnly" not in source
    assert "tenant_id = ?" not in source