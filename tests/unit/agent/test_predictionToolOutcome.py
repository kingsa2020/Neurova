# -*- coding: utf-8 -*-
"""PHL-P0 toolOutcome：Beta 后验 + 预测账配对 + AUC/ECE 复算（零 LLM）。"""
from __future__ import annotations

from neurova.agent.prediction_ledger import (
    evaluatePredictionRows,
    loadPredictionRows,
    predictToolOutcome,
    recordToolPrediction,
    settleToolPrediction,
)


def testNoHistoryIsUnevidencedNotHalf():
    prediction = predictToolOutcome("send_email", [])

    assert prediction["successProbability"] is None
    assert prediction["sampleCount"] == 0
    assert prediction["confidence"] == "unevidenced"


def testBetaPosteriorUsesJournalHistory():
    history = [
        {"status": "succeeded"},
        {"status": "succeeded"},
        {"status": "succeeded"},
        {"status": "failed"},
    ]

    prediction = predictToolOutcome("send_email", history)

    # Beta(1,1) 后验均值 = (1+3)/(2+4)
    assert prediction["successProbability"] == 0.6667
    assert prediction["sampleCount"] == 4
    assert prediction["confidence"] == "measured"


def testLedgerPairsPredictionAndOutcomeIntoReport(tmp_path):
    path = tmp_path / "predictions.jsonl"
    recordToolPrediction(
        path, "prediction-1", "send_email",
        {"toolOutcome": {"successProbability": 0.8}},
        sessionId="s1", agentId="default",
    )
    settleToolPrediction(path, "prediction-1", {"success": True})
    recordToolPrediction(
        path, "prediction-2", "send_email",
        {"toolOutcome": {"successProbability": 0.2}},
        sessionId="s1", agentId="default",
    )
    settleToolPrediction(path, "prediction-2", {"error": "boom"})

    rows = loadPredictionRows(path)
    report = evaluatePredictionRows(rows, head="toolOutcome")

    assert len(rows) == 4  # 2 prediction + 2 outcome
    assert report["sampleCount"] == 2
    assert report["auc"] == 1.0
    assert report["brier"] == 0.04
    assert report["expectedCalibrationError"] == 0.2


def testSettleIsIdempotentByPredictionId(tmp_path):
    path = tmp_path / "idem.jsonl"
    recordToolPrediction(
        path, "prediction-1", "send_email",
        {"toolOutcome": {"successProbability": 0.8}},
    )
    settleToolPrediction(path, "prediction-1", {"success": True})
    settleToolPrediction(path, "prediction-1", {"success": False})

    outcomes = [row for row in loadPredictionRows(path) if row["kind"] == "outcome"]
    assert len(outcomes) == 1
    assert outcomes[0]["success"] is True


def testSkippedPredictionsAreNotScored(tmp_path):
    path = tmp_path / "skip.jsonl"
    recordToolPrediction(
        path, "prediction-1", "send_email",
        {"toolOutcome": {"successProbability": 0.8}},
    )
    settleToolPrediction(path, "prediction-1", None, skipped=True)

    report = evaluatePredictionRows(loadPredictionRows(path), head="toolOutcome")
    assert report["sampleCount"] == 0
    assert report["auc_state"] == "unevidenced"
