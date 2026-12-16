# -*- coding: utf-8 -*-
"""PHL-P0 真账本回放：按时间顺序用“此前历史”预测下一条，算 AUC/Brier/ECE。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from neurova.agent.prediction_ledger import replayJournalPredictions
from neurova.api.endpoints.metacognition_api import getJournalPredictionReplay


def _rows():
    statuses = ["succeeded", "succeeded", "succeeded", "failed",
                "succeeded", "failed", "succeeded", "failed"]
    return [
        {"tool_name": "run_code", "status": status, "created_at": float(index)}
        for index, status in enumerate(statuses)
    ]


def testReplayUsesOnlyPriorHistoryAndReportsMetrics():
    report = replayJournalPredictions(_rows())

    assert report["sampleCount"] == 5
    assert report["auc_state"] == "measured"
    assert report["brier"] is not None


def testReplayFallsBackToGlobalHistoryForSparseTool():
    rows = [
        {"tool_name": "run_code", "status": "succeeded", "created_at": float(index)}
        for index in range(4)
    ] + [
        {"tool_name": "file_edit", "status": "succeeded", "created_at": 10.0},
        {"tool_name": "file_edit", "status": "failed", "created_at": 11.0},
    ]

    report = replayJournalPredictions(rows)

    assert report["sampleCount"] == 3
    assert report["fallbackSamples"] == 2


def testReplayIgnoresUnknownAndRunning():
    rows = _rows() + [
        {"tool_name": "run_code", "status": "unknown", "created_at": 99.0},
        {"tool_name": "run_code", "status": "running", "created_at": 100.0},
    ]

    report = replayJournalPredictions(rows)

    assert report["sampleCount"] == 5


def testReplayEndpointIsAdminReadout(monkeypatch):
    from neurova.core import tool_call_journal

    class FakeJournal:
        def recentEntries(self, limit=500):
            return _rows()

    monkeypatch.setattr(
        tool_call_journal, "get_tool_call_journal", lambda: FakeJournal()
    )

    result = asyncio.run(getJournalPredictionReplay(
        "default", limit=500,
        user={"role": "admin", "username": "root"},
    ))

    assert result["code"] == 0
    assert result["data"]["journalCount"] == 8
    assert result["data"]["report"]["sampleCount"] == 5
    assert result["data"]["learned"]["state"] == "unevidenced"


def testReplayEndpointIsAdminOnly(monkeypatch):
    from neurova.core import tool_call_journal

    class FakeJournal:
        def recentEntries(self, limit=500):
            return _rows()

    monkeypatch.setattr(
        tool_call_journal, "get_tool_call_journal", lambda: FakeJournal()
    )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(getJournalPredictionReplay(
            "default", limit=500,
            user={"role": "user", "username": "alice"},
        ))

    assert exc.value.status_code == 403


def testGateCounterfactualReportsInterruptedFailureLift():
    from neurova.agent.prediction_ledger import gateCounterfactualReport

    rows = [
        {"tool_name": "bad", "status": "failed", "created_at": float(i)}
        for i in range(4)
    ] + [
        {"tool_name": "bad", "status": "succeeded", "created_at": 4.0},
    ] + [
        {"tool_name": "good", "status": "succeeded", "created_at": float(i)}
        for i in range(5, 10)
    ]
    report = gateCounterfactualReport(rows)

    assert report["state"] == "measured"
    assert report["wouldInterrupt"] >= 1
    assert report["interruptedFailureRate"] is not None
    assert report["failureLift"] > 0
