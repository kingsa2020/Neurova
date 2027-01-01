# -*- coding: utf-8 -*-
"""本体变更台账读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.change_log import ChangeLog


def test_changeLogReadUsesTenantConnection():
    assert "TenantConnection" in inspect.getsource(ChangeLog.list)
    assert "tenantSqlPredicate" in inspect.getsource(ChangeLog.list)
    assert "tenant_sql_where" not in inspect.getsource(ChangeLog.list)
    assert "self._store._conn.execute" not in inspect.getsource(ChangeLog.list)


def test_changeLogListIsTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        log = ChangeLog(store)
        log.append("t1", "u1", "register", "shape", "s1")
        log.append("t2", "u2", "register", "shape", "s2")
        rows = log.list(tenantId="t1")
        assert [r["target_id"] for r in rows] == ["s1"]
        assert rows[0]["tenant_id"] == "t1"
    finally:
        store.close()
