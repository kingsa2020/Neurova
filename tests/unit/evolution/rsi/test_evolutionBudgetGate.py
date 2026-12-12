# -*- coding: utf-8 -*-
"""P5-1 预算门接入世代管线判据：超并发上限拒绝开代且读数可归因。"""

from __future__ import annotations

from types import SimpleNamespace

from neurova.evolution.harnessn.budget import reset_shared_budget_gate
from neurova.evolution.rsi.generation_ledger import GenerationLedger
from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
from neurova.evolution.rsi.target_registry import EvolutionTargetRegistry


def _optimization():
    return {
        "system": "tool_memory",
        "parameter": "tool_memory.success_bonus",
        "current_value": 0.1,
        "new_value": 0.2,
        "reason": "budget gate test",
    }


def testBudgetGateBlocksGenerationWhenConcurrencyFull(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "NEUROVA_EVOLUTION_BUDGET", str(tmp_path / "budget.json")
    )
    monkeypatch.setenv("NEUROVA_EVOLUTION_MAX_CONCURRENT", "1")
    reset_shared_budget_gate()
    orch = GenerationOrchestrator(
        rsiOrchestrator=SimpleNamespace(agent_id="budget-agent"),
        ledger=GenerationLedger(),
        registry=EvolutionTargetRegistry(),
    )
    # 一个已开窗世代即可触发并发上限（不真跑金丝雀，只验证开代闸）。
    orch._canaryWindows[1] = {}

    gen = orch.onRoundProposals(
        roundNo=2, feedbackSignals={}, optimizations=[_optimization()]
    )

    assert gen is None
    assert "并发世代预算" in (orch.lastPipelineError or "")
    readout = orch.budgetReadout()
    assert readout["last_block"]["blocked"] is True
    assert readout["max_concurrent"] == 1
    reset_shared_budget_gate()


def testBudgetGateAllowsWhenDisabled(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "NEUROVA_EVOLUTION_BUDGET", str(tmp_path / "budget.json")
    )
    monkeypatch.delenv("NEUROVA_EVOLUTION_MAX_CONCURRENT", raising=False)
    monkeypatch.delenv("NEUROVA_EVOLUTION_DAILY_TOKENS", raising=False)
    monkeypatch.delenv("NEUROVA_EVOLUTION_DAILY_WALL_MS", raising=False)
    reset_shared_budget_gate()
    orch = GenerationOrchestrator(
        rsiOrchestrator=SimpleNamespace(agent_id="budget-agent"),
        ledger=GenerationLedger(),
        registry=EvolutionTargetRegistry(),
    )
    allowed, reason = orch._budgetAllowsOpen()
    assert allowed is True and reason == ""
    reset_shared_budget_gate()
