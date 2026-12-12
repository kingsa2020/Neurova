# -*- coding: utf-8 -*-
"""联合世代臂应用登记（金丝雀回滚联动）账本判据。"""

from __future__ import annotations

from neurova.evolution.rsi.generation_ledger import GenerationLedger


def testArmApplicationsRoundtripAndDedupe(tmp_path):
    path = tmp_path / "generations.json"
    ledger = GenerationLedger(statePath=path)
    gen = ledger.openGeneration(None, [], [], "abc1234", roundNo=1)

    ledger.recordArmApplications(
        gen.generationNo,
        [{"source": "eval", "candidate_id": "evo-1", "kind": "text", "approver": "a"}],
    )
    ledger.recordArmApplications(
        gen.generationNo,
        [
            {"source": "eval", "candidate_id": "evo-1", "kind": "text", "approver": "b"},
            {"source": "external", "candidate_id": "prop-1", "kind": "patch", "approver": "b"},
        ],
    )

    reread = GenerationLedger(statePath=path).get(gen.generationNo)
    assert reread is not None
    assert len(reread.armApplications) == 2
    byId = {item["candidate_id"]: item for item in reread.armApplications}
    assert byId["evo-1"]["approver"] == "b", "同 candidate 重复登记按后者覆盖"
    assert byId["prop-1"]["kind"] == "patch"
