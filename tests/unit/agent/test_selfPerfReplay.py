# -*- coding: utf-8 -*-
"""PHL-P0 selfPerf 真运行账本回放：只用此前 completed/failed 预测下一条。"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from neurova.agent.prediction_ledger import replaySelfPerfHistory
from neurova.api.endpoints.metacognition_api import getSelfPerfReplay


def _rows():
    statuses = ["completed", "completed", "completed", "failed",
                "completed", "failed", "completed", "failed"]
    return [
        {"status": status, "created_at": float(index)}
        for index, status in enumerate(statuses)
    ]


def testSelfPerfReplayUsesPriorHistoryOnly():
    report = replaySelfPerfHistory(_rows())

    assert report["sampleCount"] == 5
    assert report["auc_state"] == "measured"
    assert report["brier"] is not None
    assert report["runCount"] == 8


def testSelfPerfReplayIgnoresNonTerminalStatuses():
    rows = _rows() + [
        {"status": "cancelled", "created_at": 99.0},
        {"status": "running", "created_at": 100.0},
    ]

    report = replaySelfPerfHistory(rows)

    assert report["sampleCount"] == 5


def testSelfPerfReplayEndpointIsAdmin(monkeypatch):
    from neurova.core import agent_run_store

    class FakeStore:
        def list_runs_for_audit(self, *, limit=500):
            return _rows()

    monkeypatch.setattr(agent_run_store, "get_agent_run_store", lambda: FakeStore())

    result = asyncio.run(getSelfPerfReplay(
        "default", limit=500,
        user={"role": "admin", "username": "root"},
    ))

    assert result["code"] == 0
    assert result["data"]["runCount"] == 8
    assert result["data"]["report"]["sampleCount"] == 5


def testSelfPerfReplayEndpointIsAdminOnly(monkeypatch):
    from neurova.core import agent_run_store

    class FakeStore:
        def list_runs_for_audit(self, *, limit=500):
            return _rows()

    monkeypatch.setattr(agent_run_store, "get_agent_run_store", lambda: FakeStore())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(getSelfPerfReplay(
            "default", limit=500,
            user={"role": "user", "username": "alice"},
        ))

    assert exc.value.status_code == 403
