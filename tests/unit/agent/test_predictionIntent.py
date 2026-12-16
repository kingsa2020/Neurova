# -*- coding: utf-8 -*-
"""PHL intent 头：无结构化标签源时如实 unevidenced，不拿猜测填概率。"""
from __future__ import annotations

from neurova.agent.prediction_ledger import (
    beginToolPrediction,
    loadPredictionRows,
    predictIntent,
)


def testIntentHeadIsExplicitlyUnevidencedWithoutStructuredSource():
    reading = predictIntent()

    assert reading["head"] == "intent"
    assert reading["state"] == "unevidenced"
    assert reading["confidence"] == "unevidenced"
    assert reading["probability"] is None
    assert reading["sampleCount"] == 0
    assert reading["reason"]


def testBeginPredictionRecordsIntentHeadAsUnevidenced(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_PREDICTIONS", "1")
    ledger = tmp_path / "predictions.jsonl"

    beginToolPrediction("file_read", {}, path=ledger, callId="call-intent")
    rows = loadPredictionRows(ledger)

    assert rows[0]["heads"]["intent"]["state"] == "unevidenced"
    assert rows[0]["heads"]["intent"]["probability"] is None
