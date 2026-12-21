# -*- coding: utf-8 -*-
"""U6 `inference_ledger`：推理报告落账/读回/租户隔离与 v65 迁移。

账本只记推理报告，不改事实（事实读写仍归 KnowledgeFactStore）。
"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.inference_ledger import InferenceLedger


@pytest.fixture
def kb(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "inference.db"))
    yield store
    store.close()


def testMigrationV65CreatesLedgerTable(kb):
    assert int(kb._conn.execute("PRAGMA user_version").fetchone()[0]) == 69
    names = {row[0] for row in kb._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "inference_ledger" in names


def testRecordReportAndReadBack(kb):
    ledger = InferenceLedger(kb)

    row = ledger.recordReport(
        agentId="default",
        tenantId="default",
        operator="deduce",
        goal={"subject": "A", "predicate": "reach", "object": "C"},
        result={"reconstructed": True, "confidence": "deterministic"},
    )

    assert row["report_id"].startswith("inf_")
    assert row["created_at"]
    got = ledger.get(row["report_id"], tenantId="default")
    assert got is not None
    assert got["operator"] == "deduce"
    assert got["agent_id"] == "default"
    assert got["tenant_id"] == "default"
    assert got["goal"] == {"subject": "A", "predicate": "reach", "object": "C"}
    assert got["result"]["reconstructed"] is True


def testTenantIsolation(kb):
    ledger = InferenceLedger(kb)
    row = ledger.recordReport(
        agentId="default", tenantId="tenantA", operator="abduce",
        goal={"subject": "A"}, result={"missing": ["q"]},
    )

    assert ledger.get(row["report_id"], tenantId="tenantA") is not None
    assert ledger.get(row["report_id"], tenantId="tenantB") is None


def testListFiltersByTenantAndAgent(kb):
    ledger = InferenceLedger(kb)
    ledger.recordReport(agentId="a1", tenantId="t1", operator="deduce",
                        goal={"subject": "A"}, result={})
    ledger.recordReport(agentId="a2", tenantId="t1", operator="deduce",
                        goal={"subject": "B"}, result={})
    ledger.recordReport(agentId="a1", tenantId="t2", operator="deduce",
                        goal={"subject": "C"}, result={})

    rows = ledger.list(tenantId="t1", agentId="a1")

    assert len(rows) == 1
    assert rows[0]["goal"] == {"subject": "A"}


def testAdminEndpointReturnsLedgerRows(kb, monkeypatch):
    import asyncio
    import neurova.knowledge.foundation as foundation
    from neurova.api.endpoints.knowledge_observability import getInferenceLedger

    InferenceLedger(kb).recordReport(
        agentId="default", tenantId="default", operator="deduce",
        goal={"subject": "A"}, result={"reconstructed": True},
    )
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: kb)

    result = asyncio.run(getInferenceLedger(
        {"role": "admin", "tenant_id": "default"}, "default", 50))

    assert len(result["data"]["items"]) == 1
    assert result["data"]["items"][0]["operator"] == "deduce"
