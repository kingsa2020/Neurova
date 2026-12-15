# -*- coding: utf-8 -*-
"""PHL sideEffect 头：只读工具 capability，不从工具名猜副作用。"""
from __future__ import annotations

from neurova.agent.prediction_ledger import (
    beginToolPrediction,
    loadPredictionRows,
    predictFailure,
    predictSideEffect,
)


def testReadOnlyToolIsClassifiedReadOnly():
    reading = predictSideEffect("file_read", {})

    assert reading["state"] == "read_only"
    assert reading["readOnly"] is True
    assert reading["writeScopes"] == ["none"]


def testWriteToolCarriesDeclaredWriteScopes():
    reading = predictSideEffect("file_write", {})

    assert reading["state"] == "write"
    assert reading["readOnly"] is False
    assert reading["writeScopes"] == ["shared"]


def testUnknownToolStaysUnevidenced():
    reading = predictSideEffect("not_a_builtin_tool", {})

    assert reading["state"] == "unknown"
    assert reading["confidence"] == "unevidenced"
    assert reading["writeScopes"] == []


def testFailureHeadUsesErrorClassMode():
    history = [
        {"tool_name": "run", "status": "failed", "error_class": "PermissionError"},
        {"tool_name": "run", "status": "failed", "error_class": "PermissionError"},
        {"tool_name": "run", "status": "failed", "error_class": "TimeoutError"},
        {"tool_name": "other", "status": "failed", "error_class": "ValueError"},
    ]

    reading = predictFailure("run", history)

    assert reading["state"] == "measured"
    assert reading["likelyClass"] == "PermissionError"
    assert reading["probability"] == 0.6667
    assert reading["sampleCount"] == 3


def testFailureHeadSparseIsUnevidenced():
    reading = predictFailure("run", [
        {"tool_name": "run", "status": "failed", "error_class": "E"},
        {"tool_name": "run", "status": "failed", "error_class": "E"},
    ])

    assert reading["state"] == "unevidenced"
    assert reading["probability"] is None


def testBeginPredictionRecordsSideEffectHead(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_PREDICTIONS", "1")
    ledger = tmp_path / "predictions.jsonl"

    callId = beginToolPrediction("file_write", {}, path=ledger, callId="call-1")
    rows = loadPredictionRows(ledger)

    assert callId == "call-1"
    assert len(rows) == 1
    assert rows[0]["heads"]["sideEffect"]["state"] == "write"
