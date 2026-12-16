# -*- coding: utf-8 -*-
"""M1 replay 观察 runner：三个逻辑日期自动跑批次、写台账，simulated 不能过生产门禁。"""
from __future__ import annotations

from neurova.benchmark.recall_observation_runner import runReplayObservationSpan


def _provider(_date):
    return {"hit5": 0.80, "mrr": 0.6789, "trapDelta": 0, "queryCount": 30}


def testReplaySpanWritesThreeSimulatedBatchesAndGateRejects(tmp_path):
    path = tmp_path / "replay.jsonl"

    result = runReplayObservationSpan(
        path,
        dates=(
            "2026-11-30T08:00:00+00:00",
            "2026-12-07T08:00:00+00:00",
            "2026-12-14T08:00:00+00:00",
        ),
        provider=_provider,
    )

    assert len(result["records"]) == 3
    assert result["gate"]["eligible"] is False
    assert result["gate"]["simulatedEligible"] is True
    assert result["gate"]["observedDays"] == 14
    assert result["gate"]["simulatedCount"] == 3
    assert result["gate"]["minQueryCount"] == 30
    assert "simulated" in result["gate"]["basis"].lower()


def testReplaySpanSameDayIsBlocked(tmp_path):
    path = tmp_path / "same.jsonl"

    result = runReplayObservationSpan(
        path,
        dates=(
            "2026-12-14T08:00:00+00:00",
            "2026-12-14T09:00:00+00:00",
            "2026-12-14T10:00:00+00:00",
        ),
        provider=_provider,
    )

    assert result["gate"]["eligible"] is False
    assert result["gate"]["observedDays"] == 0


def testReplaySpanIsIdempotentByDate(tmp_path):
    path = tmp_path / "idem.jsonl"
    dates = (
        "2026-11-30T08:00:00+00:00",
        "2026-12-07T08:00:00+00:00",
        "2026-12-14T08:00:00+00:00",
    )

    runReplayObservationSpan(path, dates=dates, provider=_provider)
    second = runReplayObservationSpan(path, dates=dates, provider=_provider)

    assert second["records"] == []
    assert second["gate"]["eligible"] is False
    assert second["gate"]["simulatedEligible"] is True
    assert second["gate"]["simulatedCount"] == 3
