# -*- coding: utf-8 -*-
"""每代遥测入账判据（P6-1/P6-3 前置）。"""

from __future__ import annotations

from neurova.evolution.rsi.generation_ledger import GenerationLedger


def testTelemetryRoundtrip(tmp_path):
    path = tmp_path / "generations.json"
    ledger = GenerationLedger(statePath=path)
    gen = ledger.openGeneration(None, [], [], "abc1234", roundNo=1)

    ledger.recordGenerationTelemetry(
        gen.generationNo,
        {"wallMs": 1234, "tokenDelta": 56, "shadowConcurrencyPeak": 3},
    )
    ledger.recordGenerationTelemetry(gen.generationNo, {"wallMs": 999})

    reread = GenerationLedger(statePath=path).get(gen.generationNo)
    assert reread is not None
    assert reread.telemetry == {
        "wallMs": 999,
        "tokenDelta": 56,
        "shadowConcurrencyPeak": 3,
    }


def testShadowQueueAndTimeoutTelemetry(monkeypatch):
    from types import SimpleNamespace

    from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
    from neurova.evolution.rsi.generation_ledger import GenerationLedger
    from neurova.evolution.rsi.target_registry import EvolutionTargetRegistry

    orch = GenerationOrchestrator(
        rsiOrchestrator=SimpleNamespace(agent_id="tel"),
        ledger=GenerationLedger(),
        registry=EvolutionTargetRegistry(),
    )
    monkeypatch.setattr(
        "neurova.evolution.rsi.policy_runtime.activeShadowConcurrency", lambda: 2
    )

    def fakeVerify(gen, change):
        return SimpleNamespace(
            overall="failed",
            verdicts={
                "shadowRun": SimpleNamespace(
                    reason="影子验证子进程 900s 内未完成"
                )
            },
        )

    monkeypatch.setattr(orch, "_verifyChange", fakeVerify)
    changes = [SimpleNamespace(changeId=f"c{i}") for i in range(4)]
    results = orch._verifyChanges(SimpleNamespace(generationNo=1), changes)
    assert len(results) == 4
    telemetry = orch._shadowRunTelemetry[1]
    assert telemetry["shadowQueueDepthPeak"] == 2
    assert telemetry["shadowTimeoutCount"] == 4
    assert telemetry["shadowFailureCount"] == 4
