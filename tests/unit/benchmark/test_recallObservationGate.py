# -*- coding: utf-8 -*-
"""M1 观察期门禁：3 批 / ≥14 天 + A/B 指标不退化。simulated 必须如实标记。"""
from __future__ import annotations

from neurova.benchmark.recall_observation_gate import evaluateObservationGate


def _record(day, *, hit5=0.80, mrr=0.68, trap=0, simulated=False, queryCount=30):
    return {
        "observedAt": "2026-12-%02dT00:00:00+00:00" % day,
        "hit5": hit5, "mrr": mrr, "trapDelta": trap,
        "queryCount": queryCount,
        "simulated": simulated,
    }


def testThreeBatchesOverTwoWeeksPasses():
    records = [_record(1), _record(8), _record(15)]

    gate = evaluateObservationGate(records)

    assert gate["eligible"] is True
    assert gate["simulatedEligible"] is False
    assert gate["batches"] == 3
    assert gate["observedDays"] == 14
    assert gate["minQueryCount"] == 30


def testSameDayDoesNotCountAsTwoWeeks():
    records = [_record(1), _record(1), _record(1)]

    gate = evaluateObservationGate(records)

    assert gate["eligible"] is False
    assert gate["observedDays"] == 0


def testMetricRegressionBlocksEligibility():
    records = [_record(1, mrr=0.60), _record(8), _record(15)]

    gate = evaluateObservationGate(records)

    assert gate["eligible"] is False
    assert "MRR" in gate["basis"]


def testSimulatedRecordsCannotSatisfyProductionObservationGate():
    records = [_record(1, simulated=True), _record(8, simulated=True),
               _record(15, simulated=True)]

    gate = evaluateObservationGate(records)

    assert gate["eligible"] is False
    assert gate["simulatedCount"] == 3
    assert "simulated" in gate["basis"].lower()


def testSimulatedRecordsAreReportedButNotEligible():
    records = [_record(1, simulated=True), _record(8, simulated=True),
               _record(15, simulated=True)]

    gate = evaluateObservationGate(records)

    assert gate["eligible"] is False
    assert gate["batches"] == 3
    assert gate["observedDays"] == 14
    assert gate["simulatedCount"] == 3
    assert gate["simulated"] is True
    assert "simulated" in gate["basis"].lower()


def testSimulatedObservationWithVolumePassesSimulatedGate():
    records = [_record(1, simulated=True), _record(8, simulated=True),
               _record(15, simulated=True)]

    gate = evaluateObservationGate(records)

    assert gate["eligible"] is False
    assert gate["simulatedEligible"] is True
    assert gate["simulatedCount"] == 3
    assert gate["minQueryCount"] == 30


def testInsufficientQueryVolumeBlocksBothGates():
    records = [_record(1, queryCount=29), _record(8), _record(15)]

    gate = evaluateObservationGate(records)

    assert gate["eligible"] is False
    assert gate["simulatedEligible"] is False
    assert gate["minQueryCount"] == 29
    assert "查询数" in gate["basis"]

