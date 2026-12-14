# -*- coding: utf-8 -*-
"""M5 每源校准读面：真实事实采纳结果 → 校准报告 + 自动 shadow/on 判定。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from neurova.api.endpoints.knowledge_observability import getSourceCalibrationReport
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


def _seed(store):
    key = store.upsertSubject("default", "订单LIVE")
    crmOk = store.upsertFact(
        "default", key, "state", "shipped", "订单已发货", confidence=0.9,
        qualifier={"_source_profile": {"sourceType": "crm"}},
    )
    crmBad = store.upsertFact(
        "default", key, "state", "lost", "订单丢失", confidence=0.9,
        qualifier={"_source_profile": {"sourceType": "crm"}},
    )
    erpOk = store.upsertFact(
        "default", key, "state", "ready", "订单就绪", confidence=0.1,
        qualifier={"_source_profile": {"sourceType": "erp"}},
    )
    store.recordAdoption(crmOk, "success")
    store.recordAdoption(crmBad, "failure")
    store.recordAdoption(erpOk, "success")


def testSourceCalibrationReportIsPerSourceAndReadOnly(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "calibration.db"))
    _seed(store)
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )

    result = asyncio.run(getSourceCalibrationReport(
        {"role": "admin", "username": "root", "tenant_id": "default"},
        agent_id="default",
    ))

    data = result["data"]
    assert data["sampleCount"] == 3
    assert data["sources"]["crm"]["sampleCount"] == 2
    assert data["sources"]["crm"]["rawEce"] == 0.4
    assert data["sources"]["crm"]["calibratedEce"] == 0.0
    assert data["sources"]["erp"]["calibratedEce"] == 0.0
    assert data["decision"]["mode"] == "shadow"
    assert "样本不足" in data["decision"]["basis"]
    store.close()


def testSourceCalibrationReportIsAdminOnly(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "calibration2.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(getSourceCalibrationReport(
            {"role": "user", "username": "alice"},
            agent_id="default",
        ))

    assert exc.value.status_code == 403
    store.close()
