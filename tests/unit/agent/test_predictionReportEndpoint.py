# -*- coding: utf-8 -*-
"""PHL-P0 读面：预测账 → AUC/Brier/ECE 报告（admin，只读）。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

import neurova.agent.prediction_ledger as prediction_ledger
from neurova.api.endpoints.metacognition_api import getPredictionReport


def _seed(tmp_path):
    path = tmp_path / "predictions.jsonl"
    prediction_ledger.recordToolPrediction(
        path, "p1", "send_email",
        {"toolOutcome": {"successProbability": 0.8}},
        agentId="default",
    )
    prediction_ledger.settleToolPrediction(path, "p1", {"success": True})
    prediction_ledger.recordToolPrediction(
        path, "p2", "send_email",
        {"toolOutcome": {"successProbability": 0.2}},
        agentId="default",
    )
    prediction_ledger.settleToolPrediction(path, "p2", {"error": "boom"})
    return path


def testPredictionReportComputesAucBrierEce(tmp_path, monkeypatch):
    path = _seed(tmp_path)
    monkeypatch.setattr(prediction_ledger, "ledgerPath", lambda: path)

    result = asyncio.run(getPredictionReport(
        "default", head="toolOutcome", limit=100,
        user={"role": "admin", "username": "root"},
    ))

    report = result["data"]["report"]
    assert report["sampleCount"] == 2
    assert report["auc"] == 1.0
    assert report["brier"] == 0.04
    assert report["expectedCalibrationError"] == 0.2
    assert result["data"]["predictionCount"] == 2


def testPredictionReportFiltersOtherAgents(tmp_path, monkeypatch):
    path = _seed(tmp_path)
    prediction_ledger.recordToolPrediction(
        path, "p3", "send_email",
        {"toolOutcome": {"successProbability": 0.9}},
        agentId="other",
    )
    prediction_ledger.settleToolPrediction(path, "p3", {"success": True})
    monkeypatch.setattr(prediction_ledger, "ledgerPath", lambda: path)

    result = asyncio.run(getPredictionReport(
        "default", head="toolOutcome", limit=100,
        user={"role": "admin", "username": "root"},
    ))

    assert result["data"]["predictionCount"] == 2
    assert result["data"]["report"]["sampleCount"] == 2


def testPredictionReportIsAdminOnly(tmp_path, monkeypatch):
    path = _seed(tmp_path)
    monkeypatch.setattr(prediction_ledger, "ledgerPath", lambda: path)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(getPredictionReport(
            "default", head="toolOutcome", limit=100,
            user={"role": "user", "username": "alice"},
        ))

    assert exc.value.status_code == 403


def testPredictionReportCarriesSurpriseProfile(tmp_path, monkeypatch):
    path = tmp_path / "predictions.jsonl"
    prediction_ledger.recordToolPrediction(
        path, "p1", "file_read", {
            "toolOutcome": {"successProbability": 0.2},
            "missingInfo": {"state": "missing", "missing": ["file_path"]},
        },
        agentId="default",
    )
    prediction_ledger.settleToolPrediction(path, "p1", {"success": True})
    monkeypatch.setattr(prediction_ledger, "ledgerPath", lambda: path)

    result = asyncio.run(getPredictionReport(
        "default", head="toolOutcome", limit=100,
        user={"role": "admin", "username": "root"},
    ))

    surprise = result["data"]["surprise"]
    assert surprise["categories"]["tool"]["outcomeSurprises"] == 1
    assert surprise["categories"]["intent"]["overAsk"] == 1
    assert surprise["readonly"] is True
