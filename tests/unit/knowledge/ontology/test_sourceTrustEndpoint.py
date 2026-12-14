# -*- coding: utf-8 -*-
"""O4 源信任读面：从同源采纳历史估 trust，样本不足不猜。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from neurova.api.endpoints.knowledge_observability import getSourceTrustReport
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


def _seed(store):
    key = store.upsertSubject("default", "订单TRUST")
    outcomes = ["success", "success", "success", "failure", "failure"]
    for index, outcome in enumerate(outcomes):
        factId = store.upsertFact(
            "default", key, "state", "s%s" % index, "说法%s" % index,
            confidence=0.8,
            qualifier={"workspace_key": "trace:%s" % index,
                       "_source_profile": {"sourceType": "crm"}},
        )
        store.recordAdoption(factId, outcome)


def testSourceTrustReportInfersFromAdoptionHistory(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "trust.db"))
    _seed(store)
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )

    result = asyncio.run(getSourceTrustReport(
        {"role": "admin", "username": "root", "tenant_id": "default"},
        agent_id="default",
    ))

    items = result["data"]["items"]
    crm = next(item for item in items if item["sourceType"] == "crm")
    assert crm["trust"] == 0.6
    assert crm["sampleCount"] == 5
    store.close()


def testSourceTrustReportIsAdminOnly(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "trust2.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(getSourceTrustReport(
            {"role": "user", "username": "alice"}, agent_id="default",
        ))

    assert exc.value.status_code == 403
    store.close()
