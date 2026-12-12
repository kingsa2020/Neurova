# -*- coding: utf-8 -*-
"""P6-1 第一片：canaryWindow 调参提议判据（只提议不应用）。"""

from __future__ import annotations

from types import SimpleNamespace

from neurova.evolution.harnessn.l3_tuning import (
    MIN_TUNING_SAMPLES,
    proposeBudgetTuning,
    proposeCanaryWindowTuning,
)
from neurova.evolution.rsi.policy import EvolutionPolicy


def _gens(n: int, *, rollbacks: int = 0):
    rows = []
    for index in range(n):
        status = "rolled_back" if index < rollbacks else "deployed"
        rows.append(SimpleNamespace(status=status))
    return rows


def testShortWindowHalvesWhenNoRollbacks():
    policy = EvolutionPolicy(canaryWindow=300)
    out = proposeCanaryWindowTuning(policy, _gens(MIN_TUNING_SAMPLES))
    assert out["state"] == "proposed"
    assert out["current"] == 300 and out["proposed"] == 150


def testRollbackDoublesWindow():
    policy = EvolutionPolicy(canaryWindow=300)
    out = proposeCanaryWindowTuning(policy, _gens(MIN_TUNING_SAMPLES, rollbacks=2))
    assert out["state"] == "proposed"
    assert out["proposed"] == 600
    assert out["rolled_back"] == 2


def testInsufficientSamplesIsUnevidenced():
    policy = EvolutionPolicy(canaryWindow=300)
    out = proposeCanaryWindowTuning(policy, _gens(5))
    assert out["state"] == "unevidenced"
    assert out["proposed"] is None


def testNullWindowHasNoBaseline():
    out = proposeCanaryWindowTuning(EvolutionPolicy(), _gens(MIN_TUNING_SAMPLES))
    assert out["state"] == "unevidenced"
    assert out["current"] is None


def testBoundaryClampsNoChange():
    policy = EvolutionPolicy(canaryWindow=60)
    out = proposeCanaryWindowTuning(policy, _gens(MIN_TUNING_SAMPLES))
    assert out["state"] == "no_change"
    assert out["proposed"] == 60


def testBudgetTuningDoublesOnlyOnOverBudgetSamples():
    policy = EvolutionPolicy()  # maxTokens=100000, maxWall=60000
    rows = [
        SimpleNamespace(telemetry={"tokenDelta": 200000, "wallMs": 1000})
        for _ in range(MIN_TUNING_SAMPLES)
    ]
    proposals = {item["field"]: item for item in proposeBudgetTuning(policy, rows)}
    assert proposals["maxTokensPerGeneration"]["state"] == "proposed"
    assert proposals["maxTokensPerGeneration"]["proposed"] == 200000
    assert proposals["maxWallMs"]["state"] == "no_change"


def testBudgetTuningInsufficientSamples():
    policy = EvolutionPolicy()
    rows = [SimpleNamespace(telemetry={"tokenDelta": 1, "wallMs": 1})]
    for item in proposeBudgetTuning(policy, rows):
        assert item["state"] == "unevidenced"
