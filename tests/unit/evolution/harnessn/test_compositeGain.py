# -*- coding: utf-8 -*-
"""P6-3 复合增益六指标族判据（只聚合已有读数，缺证据 unmeasured）。"""

from __future__ import annotations

from types import SimpleNamespace

from neurova.evolution.harnessn.composite_gain import compositeGainReadout
from neurova.evolution.rsi.gate_verdict import GateVerdict


def _gen(status: str, overall: str = "passed", retried: bool = False, telemetry=None):
    verdicts = {"overall": GateVerdict.passed("ok") if overall == "passed"
                else GateVerdict.failed("bad")}
    if retried:
        verdicts["overall.preNarrow"] = GateVerdict.failed("first try failed")
    return SimpleNamespace(
        status=status, verdicts=verdicts, telemetry=dict(telemetry or {})
    )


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


def testUnitBudgetGainUsesGenerationTelemetry():
    readout = compositeGainReadout(
        generations=[
            _gen(
                "deployed",
                telemetry={
                    "tokenDelta": 1000,
                    "gain": 0.2,
                    "gainEvidenced": True,
                },
            ),
            _gen(
                "deployed",
                telemetry={
                    "tokenDelta": 1000,
                    "gain": 0.0,
                    "gainEvidenced": False,
                },
            ),
        ]
    )
    family = readout["unit_budget_gain"]
    assert family["state"] == "measured"
    assert family["value"] == 0.1  # 0.2 gain / 2k tokens
    assert family["evidence"]["tokens"] == 2000


def testGammaFamilyRemovesNoopConditionalAndStaysUnmeasured():
    import ast
    from pathlib import Path

    from neurova.evolution.harnessn import composite_gain

    tree = ast.parse(Path(composite_gain.__file__).read_text(encoding="utf-8"))
    readoutFunc = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "compositeGainReadout"
    )
    noopBranches = [
        ast.unparse(node)
        for node in ast.walk(readoutFunc)
        if isinstance(node, ast.IfExp) and ast.dump(node.body) == ast.dump(node.orelse)
    ]
    assert noopBranches == [], f"复合增益不应保留两支同值的三元式：{noopBranches}"

    for state in ("passed", "failed", ""):
        readout = compositeGainReadout(generations=[], improverProbe={"state": state})
        assert readout["improver_gamma"]["state"] == "unmeasured"
        assert readout["improver_gamma"]["value"] is None
