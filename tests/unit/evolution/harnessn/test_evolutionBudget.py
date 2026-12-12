# -*- coding: utf-8 -*-
"""P5-1 全局演化预算门判据。"""

from __future__ import annotations

from neurova.evolution.harnessn.budget import EvolutionBudgetGate


def testDisabledGateAlwaysAllows():
    gate = EvolutionBudgetGate()
    assert gate.configured() is False
    assert gate.check(openCanaries=99) == (True, "")


def testConcurrentAndDailyLimits(tmp_path):
    gate = EvolutionBudgetGate(
        path=tmp_path / "budget.json",
        maxConcurrent=2,
        maxDailyTokens=100,
        maxDailyWallMs=1000,
    )
    assert gate.check(openCanaries=1) == (True, "")
    allowed, reason = gate.check(openCanaries=2)
    assert allowed is False and "并发世代预算" in reason

    gate.recordGeneration(tokens=60, wallMs=400)
    allowed, reason = gate.check(openCanaries=0)
    assert allowed is True
    gate.recordGeneration(tokens=50, wallMs=700)
    allowed, reason = gate.check(openCanaries=0)
    assert allowed is False
    assert "token 预算" in reason or "墙钟预算" in reason


def testPersistenceAndReadout(tmp_path):
    path = tmp_path / "budget.json"
    gate = EvolutionBudgetGate(path=path, maxDailyTokens=100)
    gate.recordGeneration(tokens=30, wallMs=500)
    gate.recordBlock("并发世代预算已满")

    reread = EvolutionBudgetGate(path=path, maxDailyTokens=100)
    readout = reread.readout()
    assert readout["tokens"] == 30
    assert readout["wall_ms"] == 500
    assert readout["blocked"] == 1
    assert readout["blocked_by"] == {"budget_gate": 1}
    assert readout["configured"] is True
    assert readout["max_daily_tokens"] == 100
