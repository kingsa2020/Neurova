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
