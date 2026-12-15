# -*- coding: utf-8 -*-
"""O3 生产预测读面：AUC/AP/ECE + 按源分组，admin-only。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from neurova.api.endpoints.knowledge_observability import getOutcomePredictionReport
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


def testOutcomePredictionReportReadsAdoptionOutcomes(tmp_path, monkeypatch):
    import neurova.knowledge.foundation as foundation

    store = KnowledgeFactStore(str(tmp_path / "o3.db"))
    keyA = store.upsertSubject("default", "A")
    good = store.upsertFact("default", keyA, "has_status", "paid", "A has_status paid")
    keyB = store.upsertSubject("default", "B")
    bad = store.upsertFact("default", keyB, "has_status", "void", "B has_status void")
    store.recordAdoption(good, "success")
    store.recordAdoption(bad, "failure")
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    result = asyncio.run(getOutcomePredictionReport(
        {"role": "admin", "tenant_id": "default"}, "default"))
    data = result["data"]

    assert data["sampleCount"] >= 2
    assert data["labelledCount"] >= 2
    assert data["overall"]["auc"] is not None
    assert data["bySource"]
    store.close()


def testOutcomePredictionReportIsAdminOnly():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(getOutcomePredictionReport({"role": "user"}, "default"))

    assert exc.value.status_code == 403
