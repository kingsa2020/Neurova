# -*- coding: utf-8 -*-
"""EvolutionPolicy 运行时消费判据（P3-2 后续）。

钉住：最新入账策略版本 → canaryWindow / shadowConcurrency / 单代预算；
无策略版本时回落到治理默认；注入值（测试）仍最高优先。
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from neurova.evolution.rsi.generation_ledger import GenerationLedger
from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
from neurova.evolution.rsi.policy import (
    EvolutionPolicy,
    get_shared_policy_ledger,
    reset_shared_policy_ledger,
)
from neurova.evolution.rsi.shadow_verify import ShadowChange


@pytest.fixture(autouse=True)
def _policyLedger(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_EVOLUTION_POLICY", str(tmp_path / "policy.json"))
    reset_shared_policy_ledger()
    yield
    reset_shared_policy_ledger()


def _registerPolicy(**overrides):
    policy = EvolutionPolicy(**{
        "sourceWeights": {"rsi": 0.5, "eval": 0.3, "external": 0.2},
        "maxTokensPerGeneration": 5000,
        "maxWallMs": 1234,
        "shadowConcurrency": 3,
        "canaryWindow": 120,
        "gateThresholds": None,
        **overrides,
    })
    get_shared_policy_ledger().register("P_rt", "runtime policy", policy)
    return policy


def testNoPolicyUsesGovernanceDefaults():
    from neurova.evolution.rsi import policy_runtime

    assert policy_runtime.activeEvolutionPolicy() is None
    assert policy_runtime.activeCanaryWindow() is None
    assert policy_runtime.activeShadowConcurrency() == 1
    assert policy_runtime.activeGenerationBudget() is None
    assert policy_runtime.activeSourceWeights() is None


def testPolicyVersionDrivesRuntimeValues():
    from neurova.evolution.rsi import policy_runtime

    _registerPolicy()
    assert policy_runtime.activeCanaryWindow() == 120
    assert policy_runtime.activeShadowConcurrency() == 3
    assert policy_runtime.activeGenerationBudget() == (5000, 1234)
    assert policy_runtime.activeSourceWeights() == {"rsi": 0.5, "eval": 0.3, "external": 0.2}


def testBudgetViolationHonest():
    from neurova.evolution.rsi.policy_runtime import budgetViolation

    assert budgetViolation(None, elapsedMs=999999, tokenDelta=999999) == ""
    assert budgetViolation((100, 1000), elapsedMs=1000, tokenDelta=100) == ""
    assert "墙钟" in budgetViolation((100, 1000), elapsedMs=1001, tokenDelta=10)
    assert "token" in budgetViolation((100, 1000), elapsedMs=10, tokenDelta=101)


def testOrchestratorCanaryWindowPrefersPolicyThenInjection(monkeypatch):
    orch = GenerationOrchestrator(ledger=GenerationLedger())
    monkeypatch.setattr(
        "neurova.security.governance_settings.resolveRsiCanaryWindowSeconds",
        lambda: 77,
    )
    assert orch._resolveCanaryWindowSeconds() == 77.0

    _registerPolicy()
    assert orch._resolveCanaryWindowSeconds() == 120.0
    injected = GenerationOrchestrator(
        ledger=GenerationLedger(), canaryWindowSeconds=0.25
    )
    assert injected._resolveCanaryWindowSeconds() == 0.25


def testShadowConcurrencyRunsCandidatesInParallel(monkeypatch):
    from neurova.evolution.rsi import policy_runtime

    orch = GenerationOrchestrator(ledger=GenerationLedger())
    monkeypatch.setattr(orch, "_shadow", lambda: None)
    monkeypatch.setattr(policy_runtime, "activeShadowConcurrency", lambda: 3)
    lock = threading.Lock()
    state = {"active": 0, "max": 0}

    def fakeVerify(gen, change):
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        time.sleep(0.05)
        with lock:
            state["active"] -= 1
        return SimpleNamespace(verdicts={})

    monkeypatch.setattr(orch, "_verifyChange", fakeVerify)
    changes = [ShadowChange(changeId="c1"), ShadowChange(changeId="c2"),
               ShadowChange(changeId="c3")]
    results = orch._verifyChanges(SimpleNamespace(generationNo=1), changes)
    assert len(results) == 3
    assert state["max"] >= 2, "策略并发度 >1 时必须真的并行验证"


def testGenerationBudgetRejectsOverBudget(monkeypatch):
    """策略预算接入真实开代路径：超限世代 rejected，原因点名预算。"""
    from neurova.evolution.rsi import policy_runtime
    from neurova.evolution.rsi.gate_verdict import GateVerdict
    from neurova.evolution.rsi.shadow_verify import ShadowRunResult
    from neurova.evolution.rsi.target_registry import EvolutionTargetRegistry

    orch = GenerationOrchestrator(
        ledger=GenerationLedger(), registry=EvolutionTargetRegistry()
    )

    def fakeVerify(gen, change):
        return ShadowRunResult(
            changeId=change.changeId, kind=change.kind,
            verdicts={
                "build": GateVerdict.passed("ok"),
                "health": GateVerdict.passed("ok"),
                "startup": GateVerdict.passed("ok"),
                "minimalChat": GateVerdict.passed("ok"),
                "toolExecution": GateVerdict.passed("ok"),
            },
            overall="passed", durationMs=1, dataRoot="", workspace="",
        )

    monkeypatch.setattr(orch, "_verifyChanges",
                        lambda gen, changes: [fakeVerify(gen, c) for c in changes])
    monkeypatch.setattr(policy_runtime, "activeGenerationBudget", lambda: (10_000, 1))
    gen = orch.onRoundProposals(
        roundNo=1,
        feedbackSignals={},
        optimizations=[{
            "system": "tool_memory",
            "parameter": "tool_memory.success_bonus",
            "current_value": 0.1,
            "new_value": 0.2,
            "reason": "预算测试",
        }],
    )
    assert gen is not None and gen.status == "rejected"
    assert gen.decision is not None and "超出策略预算" in gen.decision.reason
