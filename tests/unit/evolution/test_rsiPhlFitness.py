# -*- coding: utf-8 -*-
"""V6 RSI fitness：预测误差 + 任务成功率的联合分只读读数。"""
from __future__ import annotations

from neurova.agent.prediction_ledger import phlFitnessReadout
from neurova.evolution.rsi import integration_manager


def _history(count=30):
    return [
        {"tool_name": "run_code",
         "status": "succeeded" if index % 5 else "failed",
         "created_at": float(index)}
        for index in range(count)
    ]


def testFitnessReadoutCombinesSuccessRateAndBrier():
    report = phlFitnessReadout(_history())

    assert report["state"] == "measured"
    assert 0.0 <= report["fitness"] <= 1.0
    expected = round(
        0.5 * report["successRate"] + 0.5 * (1.0 - report["brier"]), 4)
    assert report["fitness"] == expected
    assert report["formula"] == "0.5*successRate+0.5*(1-brier)"


def testFitnessReadoutIsUnevidencedWithoutSamples():
    report = phlFitnessReadout([])

    assert report["state"] == "unevidenced"
    assert report["sampleCount"] == 0


def testRsiToolMemoryUsesPhlFitnessWhenNoDirectScore(monkeypatch):
    monkeypatch.setattr(
        integration_manager, "_phl_fitness_signals",
        lambda: {"state": "measured", "fitness": 0.72},
    )
    signal = integration_manager._augment_with_real_sources(
        "tool_memory", object(), {})

    assert signal["phl_fitness"]["fitness"] == 0.72
    assert signal["performance_score"] == 0.72


def testRsiKeepsExistingPerformanceScore(monkeypatch):
    monkeypatch.setattr(
        integration_manager, "_phl_fitness_signals",
        lambda: {"state": "measured", "fitness": 0.72},
    )
    signal = integration_manager._augment_with_real_sources(
        "tool_memory", object(), {"performance_score": 0.91})

    assert signal["phl_fitness"]["fitness"] == 0.72
    assert signal["performance_score"] == 0.91
