# -*- coding: utf-8 -*-
"""决策账本读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.decision_ledger import DecisionLedger


def _record(ledger: DecisionLedger, tenant: str, decision_id: str) -> None:
    ledger.recordDecision(
        tenantId=tenant, category="routing", scenario="s", reasoning="r",
        outcome="accepted", confidence=0.8, decisionMaker="u1",
        decisionId=decision_id,
    )


def test_decisionLedgerReadsUseTenantConnection():
    assert "TenantConnection" in inspect.getsource(DecisionLedger.get)
    assert "TenantConnection" in inspect.getsource(DecisionLedger.list)
    assert "tenantSqlPredicate" in inspect.getsource(DecisionLedger.list)
    assert "tenant_sql_where" not in inspect.getsource(DecisionLedger.get)
    assert "tenant_sql_where" not in inspect.getsource(DecisionLedger.list)
    assert "self._store._conn.execute" not in inspect.getsource(DecisionLedger.get)
    assert "self._store._conn.execute" not in inspect.getsource(DecisionLedger.list)


def test_decisionLedgerReadsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        ledger = DecisionLedger(store)
        _record(ledger, "t1", "dec_t1")
        _record(ledger, "t2", "dec_t2")
        assert [r["decision_id"] for r in ledger.list(tenantId="t1")] == ["dec_t1"]
        assert ledger.get("dec_t2", tenantId="t1") is None
        assert ledger.get("dec_t1", tenantId="t1")["category"] == "routing"
    finally:
        store.close()
