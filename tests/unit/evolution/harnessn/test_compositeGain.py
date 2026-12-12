# -*- coding: utf-8 -*-
"""P6-3 复合增益六指标族判据（只聚合已有读数，缺证据 unmeasured）。"""

from __future__ import annotations

from types import SimpleNamespace

from neurova.evolution.harnessn.composite_gain import compositeGainReadout
from neurova.evolution.rsi.gate_verdict import GateVerdict


def _gen(status: str, overall: str = "passed", retried: bool = False):
    verdicts = {"overall": GateVerdict.passed("ok") if overall == "passed"
                else GateVerdict.failed("bad")}
    if retried:
        verdicts["overall.preNarrow"] = GateVerdict.failed("first try failed")
    return SimpleNamespace(status=status, verdicts=verdicts)


def testCompositeGainAggregatesAvailableMetrics():
    readout = compositeGainReadout(
        generations=[
            _gen("deployed", "passed"),
            _gen("rolled_back", "passed"),
            _gen("rejected", "failed"),
            _gen("gated", "passed"),
            _gen("deployed", "passed", retried=True),
        ],
        improverProbe={"state": "passed", "score": 0.4},
        coverage={"covered": ["a", "b"], "expected": ["a", "b", "c", "d"]},
    )

    assert readout["candidate_survival"]["value"] == 0.5  # 2 deployed / 4 terminal
    assert readout["candidate_survival"]["evidence"]["terminal"] == 4
    # 门禁 5 代都有 overall；一次通过=非失败且无窄化键 → deployed/rolled/gated
    assert readout["gate_first_pass"]["value"] == 0.6
    assert readout["improver_gamma"]["state"] == "measured"
    assert readout["improver_gamma"]["value"] == 0.4
    assert readout["evolution_coverage"]["value"] == 0.5
    assert readout["unit_budget_gain"]["state"] == "unmeasured"
    assert readout["composite_baseline"]["state"] == "unmeasured"


def testCompositeGainHonestWhenNoEvidence():
    readout = compositeGainReadout(generations=[])
    for name in (
        "candidate_survival",
        "gate_first_pass",
        "improver_gamma",
        "evolution_coverage",
    ):
        assert readout[name]["state"] == "unmeasured"
        assert readout[name]["value"] is None
    assert readout["unit_budget_gain"]["state"] == "unmeasured"
    assert readout["composite_baseline"]["state"] == "unmeasured"
