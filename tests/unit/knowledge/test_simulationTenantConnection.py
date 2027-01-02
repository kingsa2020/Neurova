# -*- coding: utf-8 -*-
"""Simulation 快照/标签/台账/SQL 走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import simulation


def test_simulationSqlSitesUseTenantConnection():
    for fn in (
        simulation._snapshot,
        simulation._labelOf,
        simulation.runSimulation,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenantSqlPredicate" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "._conn.execute" not in source, fn.__name__
    ledgerSource = inspect.getsource(simulation._appendLedger)
    assert "TenantConnection" in ledgerSource
    assert ":__tenantScope" in ledgerSource
    assert "._conn.execute" not in ledgerSource
    assert "queryReadOnly" not in inspect.getsource(simulation.runSimulation)


def test_simulationReadsAndLedgerAreTenantScoped(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "kb.db"))
    try:
        keyT1 = store.upsertSubject("a1", "订单S1", tenantId="t1")
        factT1 = store.upsertFact("a1", keyT1, "has_name", "甲", "has_name 甲 正文",
                                  tenantId="t1")
        keyT2 = store.upsertSubject("a1", "订单S2", tenantId="t2")
        store.upsertFact("a1", keyT2, "has_name", "乙", "has_name 乙 正文",
                         tenantId="t2")
        assert list(simulation._snapshot(store, "a1", "t1")) == [factT1]
        assert simulation._labelOf(store, keyT1, tenantId="t1") == "订单S1"
        assert simulation._labelOf(store, keyT2, tenantId="t1") == keyT2
        simId = simulation._appendLedger(
            store, "t1", "a1", {"agentId": "a1"}, {}, {"added_count": 0}
        )
        rows = store.queryReadOnly(
            "SELECT tenant_id FROM ontology_simulations WHERE simulation_id = ?",
            (simId,),
        )
        assert [r["tenant_id"] for r in rows] == ["t1"]
    finally:
        store.close()