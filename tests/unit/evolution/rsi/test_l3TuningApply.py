# -*- coding: utf-8 -*-
"""P6-1 应用接线：canaryWindow 提议 → 策略版本账 + phase≥4 自动档。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.evolution.rsi.generation_ledger import GenerationLedger
from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
from neurova.evolution.rsi.policy import (
    EvolutionPolicy,
    get_shared_policy_ledger,
    reset_shared_policy_ledger,
)


@pytest.fixture(autouse=True)
def _policyLedger(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_EVOLUTION_POLICY", str(tmp_path / "policy.json"))
    reset_shared_policy_ledger()
    get_shared_policy_ledger().register(
        "P_0", "base", EvolutionPolicy(canaryWindow=300)
    )
    yield
    reset_shared_policy_ledger()


def _orch(phase: int = 1) -> GenerationOrchestrator:
    rsi = SimpleNamespace(
        agent_id="l3-agent",
        deployment_controller=SimpleNamespace(get_current_phase=lambda: phase),
    )
    return GenerationOrchestrator(
        rsiOrchestrator=rsi, ledger=GenerationLedger()
    )


def testApplyRegistersNewPolicyVersion(monkeypatch):
    orch = _orch()
    monkeypatch.setattr(
        orch,
        "l3TuningProposal",
        lambda: {"state": "proposed", "current": 300, "proposed": 600},
    )

    result = orch.applyL3Tuning(approved_by="admin1")

    assert result["applied"] is True
    assert result["newVersion"] == "P_0+l3c600"
    latest = get_shared_policy_ledger().latest()
    assert EvolutionPolicy.fromDict(latest["policy"]).canaryWindow == 600


def testApplyRejectsWhenNoProposal():
    orch = _orch()
    with pytest.raises(ValueError, match="无 canaryWindow 调参候选"):
        orch.applyL3Tuning(approved_by="admin1")


def testAutoApplyBelowPhaseDoesNothing(monkeypatch):
    orch = _orch(phase=3)
    called: list = []
    monkeypatch.setattr(
        orch, "applyL3Tuning", lambda **kwargs: called.append(kwargs)
    )
    out = orch.autoApplyL3Tuning()
    assert out["applied"] is False and out["reason"] == "phase_below_4"
    assert called == []


def testAutoApplyAtPhaseFourUsesAutoApprover(monkeypatch):
    orch = _orch(phase=4)
    called: list = []

    def fakeApply(**kwargs):
        called.append(kwargs)
        return {"applied": True, "newVersion": "P_0+l3c600"}

    monkeypatch.setattr(orch, "applyL3Tuning", fakeApply)
    out = orch.autoApplyL3Tuning()
    assert out["applied"] is True
    assert called == [{"approved_by": "auto:rsi:phase4"}]


def testApplyBudgetFieldRegisters(tkey=0):
    orch = _orch()
    orch.l3TuningProposal = lambda: {
        "state": "no_change",
        "budget": [
            {
                "field": "maxTokensPerGeneration",
                "state": "proposed",
                "current": 100000,
                "proposed": 200000,
            }
        ],
    }
    result = orch.applyL3Tuning(
        approved_by="admin1", field="maxTokensPerGeneration"
    )
    assert result["newVersion"] == "P_0+l3t200000"
    latest = get_shared_policy_ledger().latest()
    policy = EvolutionPolicy.fromDict(latest["policy"])
    assert policy.maxTokensPerGeneration == 200000
    assert policy.canaryWindow == 300


def testApplyShadowConcurrencyField():
    orch = _orch()
    orch.l3TuningProposal = lambda: {
        "shadowConcurrency": {
            "field": "shadowConcurrency",
            "state": "proposed",
            "current": 1,
            "proposed": 2,
        }
    }
    result = orch.applyL3Tuning(
        approved_by="admin1", field="shadowConcurrency"
    )
    assert result["newVersion"] == "P_0+l3s2"
    latest = get_shared_policy_ledger().latest()
    policy = EvolutionPolicy.fromDict(latest["policy"])
    assert policy.shadowConcurrency == 2
    assert policy.canaryWindow == 300
