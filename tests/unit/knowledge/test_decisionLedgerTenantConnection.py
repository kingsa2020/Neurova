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


def test_decisionLedgerRemainingSqlSitesUseTenantConnection():
    for fn in (
        DecisionLedger.recordDecision,
        DecisionLedger.linkDecisions,
        DecisionLedger._downstreamClosure,
        DecisionLedger.traceDecisionChain,
        DecisionLedger.findPrecedents,
        DecisionLedger._ownerMatches,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "self._store._conn.execute" not in source, fn.__name__


def test_decisionLedgerLinksAndSearchAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        ledger = DecisionLedger(store)
        _record(ledger, "t1", "dec_a")
        _record(ledger, "t1", "dec_b")
        _record(ledger, "t2", "dec_c")
        ledger.linkDecisions("dec_a", "dec_b", "caused", tenantId="t1")
        try:
            ledger.linkDecisions("dec_a", "dec_c", "caused", tenantId="t1")
            raise AssertionError("跨租户链接端点必须被拒")
        except LookupError:
            pass
        chain = ledger.traceDecisionChain("dec_a", "down", tenantId="t1")
        assert [r["decision_id"] for r in chain] == ["dec_b"]
        assert ledger.findPrecedents("s", tenantId="t1")[0]["decision_id"] in {"dec_a", "dec_b"}
        assert all(r["decision_id"] != "dec_c" for r in ledger.findPrecedents("s", tenantId="t1"))
        assert ledger.findPrecedents("s", tenantId="t2")[0]["decision_id"] == "dec_c"
    finally:
        store.close()
