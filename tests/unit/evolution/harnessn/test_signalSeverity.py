# -*- coding: utf-8 -*-
"""P5-1 信号分级契约判据（与历史升级口径逐值一致）。"""

from __future__ import annotations

from neurova.evolution.harnessn.signals import classifySignal, extractPerformance


def testExtractPerformancePriority():
    assert extractPerformance({"performance_score": 0.4, "success_rate": 0.9}) == 0.4
    assert extractPerformance({"success_rate": 0.3}) == 0.3
    assert extractPerformance({"stability": 1.5}) is None
    assert extractPerformance({}) is None


def testSeverityClassification():
    high = classifySignal({"performance_score": 0.2})
    assert high["severity"] == "high" and high["reason"] == "low_performance"

    blind = classifySignal({"performance_score": 0.9}, measurementBlind=True)
    assert blind["severity"] == "high" and blind["reason"] == "measurement_blind"

    above = classifySignal({"performance_score": 0.8})
    assert above["severity"] == "none" and above["reason"] == "above_threshold"

    missing = classifySignal({}, measurementBlind=True)
    assert missing["severity"] == "none"
    assert missing["reason"] == "no_performance_reading"


def testNonMappingSignal():
    out = classifySignal(None)  # type: ignore[arg-type]
    assert out["severity"] == "none" and out["reason"] == "not_a_mapping"
