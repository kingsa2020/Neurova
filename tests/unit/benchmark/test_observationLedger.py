# -*- coding: utf-8 -*-
"""M1 观察台账：两周模拟数据注入、幂等读取与门禁判定。"""
from __future__ import annotations

from neurova.benchmark.observation_ledger import (
    injectObservationWindow,
    loadObservations,
    observationGateFromLedger,
)


def testInjectTwoWeekWindowWritesThreeBatches(tmp_path):
    path = tmp_path / "recall_observations.jsonl"

    records = injectObservationWindow(
        path, start="2026-01-01T00:00:00+00:00",
    )

    assert len(records) == 3
    assert len(loadObservations(path)) == 3
    gate = observationGateFromLedger(path)
    assert gate["eligible"] is False
    assert gate["observedDays"] == 14
    assert gate["simulatedCount"] == 3
    assert "simulated" in gate["basis"].lower()


def testInjectionIsIdempotentByBatchId(tmp_path):
    path = tmp_path / "obs.jsonl"

    injectObservationWindow(path, start="2026-01-01T00:00:00+00:00")
    second = injectObservationWindow(path, start="2026-01-01T00:00:00+00:00")

    assert second == []
    assert len(loadObservations(path)) == 3


def testSameDayInjectionCannotPassGate(tmp_path):
    path = tmp_path / "same_day.jsonl"

    injectObservationWindow(
        path, start="2026-01-01T00:00:00+00:00", spacingDays=0,
    )
    gate = observationGateFromLedger(path)

    assert gate["eligible"] is False
    assert gate["observedDays"] == 0
