# -*- coding: utf-8 -*-
"""MIE-P1 shadow 读面：admin 手动触发掩码推理，只读、返回报告。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

import neurova.knowledge.foundation as foundation
from neurova.api.endpoints.knowledge_observability import (
    MaskedReasoningRequest,
    runMaskedReasoningShadow,
)
from tests.unit.knowledge.ontology.test_maskedReasoning import _storeWithRules


def testShadowReadoutReturnsMaskedReasoningReport(tmp_path, monkeypatch):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=True)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    result = asyncio.run(
        runMaskedReasoningShadow(
            MaskedReasoningRequest(ratio=0.5, limit=5, agent_id="default"),
            {"role": "admin", "username": "root", "tenant_id": "default"},
        )
    )

    report = result["data"]
    assert result["code"] == 0
    assert report["maskedCount"] >= 1
    assert report["maskedCount"] <= 5
    assert report["readonly"]["written"] is False
    assert "metrics" in report and "cases" in report


def testShadowReadoutIsAdminOnly(tmp_path, monkeypatch):
    store, _ids, _derived = _storeWithRules(tmp_path, twoPaths=True)
    monkeypatch.setattr(foundation, "get_knowledge_fact_store", lambda: store)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            runMaskedReasoningShadow(
                MaskedReasoningRequest(ratio=0.5, limit=5, agent_id="default"),
                {"role": "user", "username": "alice"},
            )
        )

    assert exc.value.status_code == 403
