# -*- coding: utf-8 -*-
"""B1 问题投影账——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 B1）：
- 构造强制 ``ownerAgentId``（缺/空/空白 fail-closed）；
- 只投影本 agent 世代：他 agent 世代不进投影（跨 agent 判据）；
- 无主旧行 fail-closed 排除且 ``excludedLegacy`` 计数留痕；
- 分组键 ``(ownerAgentId, targetId, parameter, 方向)``：同参数同方向两代归并、
  反向不互并（方向取 ``ref`` 中 ``current -> new`` 的符号）；
- 失败尝试完整保留（rejected/rolledBack 与 decision 理由逐字在案）；
- ``readoutForPrompt(maxChars)`` 有界投影：超预算截断并显式标注；
- 空账本三态（空输入/全无主/全他主）不异常；
- 真账本链路：开代→判据→裁决→拒账→注记→``listAll()``→投影全字段对得上。
"""

import pytest

from neurova.evolution.rsi.gate_verdict import GateVerdict
from neurova.evolution.rsi.generation_ledger import (
    ChangeRef,
    DecisionRef,
    EvolutionGeneration,
    GenerationLedger,
)


def _gen(
    no,
    *,
    owner="agent-a",
    ref="p.threshold: 1 -> 2",
    targetId="rsi.parameterFamily",
    status="deployed",
    rationale="setpoint 梯度",
    predicted=None,
    observed=None,
    decision=None,
    verdicts=None,
):
    return EvolutionGeneration(
        generationNo=no,
        parentNo=None,
        basisCommit="abc1234",
        createdAt="2026-11-30T00:00:00+00:00",
        signals=[],
        changes=[
            ChangeRef(
                targetId=targetId,
                kind="parameter",
                ref=ref,
                rationale=rationale,
                predictedTargets=list(predicted or []),
                observedOutcome=dict(observed or {}),
            )
        ],
        verdicts=dict(verdicts or {}),
        decision=decision,
        status=status,
        roundNo=no,
        ownerAgentId=owner,
    )


class TestConstructionAndIsolation:
    def test_constructorRequiresOwnerAgentId(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        with pytest.raises(ValueError):
            ProblemLedger([])
        with pytest.raises(ValueError):
            ProblemLedger([], ownerAgentId="")
        with pytest.raises(ValueError):
            ProblemLedger([], ownerAgentId="   ")

    def test_sameParameterSameDirectionMergesAsOneProblem(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        gens = [
            _gen(1, observed={"gain": 0.1}),
            _gen(3, observed={"gain": 0.2}, status="gated"),
        ]
        groups = ProblemLedger(gens, ownerAgentId="agent-a").groupProblems()
        assert len(groups) == 1
        group = groups[0]
        assert group["ownerAgentId"] == "agent-a"
        assert group["targetId"] == "rsi.parameterFamily"
        assert group["parameter"] == "p.threshold"
        assert group["direction"] == "up"
        assert group["attemptCount"] == 2
        # 时间升序（账本序 = generationNo 升序）
        assert [a["generationNo"] for a in group["attempts"]] == [1, 3]

    def test_reverseDirectionDoesNotMerge(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        gens = [
            _gen(1, ref="p.threshold: 1 -> 2"),
            _gen(2, ref="p.threshold: 2 -> 1"),
        ]
        groups = ProblemLedger(gens, ownerAgentId="agent-a").groupProblems()
        assert len(groups) == 2
        assert {g["direction"] for g in groups} == {"up", "down"}

    def test_otherAgentGenerationsExcluded(self):
        """跨 agent 判据：同参数的他 agent 世代不进本 agent 投影。"""
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        gens = [
            _gen(1, owner="agent-a", rationale="a 的尝试"),
            _gen(2, owner="agent-b", rationale="b 的尝试"),
        ]
        groups = ProblemLedger(gens, ownerAgentId="agent-a").groupProblems()
        assert len(groups) == 1
        rationales = [a["rationale"] for a in groups[0]["attempts"]]
        assert rationales == ["a 的尝试"]

    def test_unownedRowsFailClosedExcludedWithCount(self):
        """无主旧行（A0 之前的 legacy）排除且 excludedLegacy 计数留痕。"""
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        gens = [
            _gen(1, owner="agent-a"),
            _gen(2, owner="agent-a"),
            _gen(3, owner="", rationale="无主旧行"),
        ]
        ledger = ProblemLedger(gens, ownerAgentId="agent-a")
        groups = ledger.groupProblems()
        assert ledger.excludedLegacy == 1
        all_attempts = [a for g in groups for a in g["attempts"]]
        assert "无主旧行" not in [a["rationale"] for a in all_attempts]
        assert len(all_attempts) == 2

    def test_nonGenerationRowsRejected(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        with pytest.raises(ValueError):
            ProblemLedger([_gen(1), 42], ownerAgentId="agent-a")

    def test_dictRowsCoerced(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        raw = _gen(1)
        groups = ProblemLedger([raw.to_dict()], ownerAgentId="agent-a").groupProblems()
        assert len(groups) == 1
        assert groups[0]["attemptCount"] == 1


class TestGroupingSemantics:
    def test_directionParsingFromRef(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        cases = {
            "p: 1 -> 2": "up",
            "p: 2 -> 1": "down",
            "p: 5 -> 5": "flat",
            "p: a -> b": "unknown",
            "纯文本无箭头": "unknown",
        }
        gens = [
            _gen(i + 1, ref=ref, targetId=f"t{i}")
            for i, ref in enumerate(cases)
        ]
        groups = ProblemLedger(gens, ownerAgentId="agent-a").groupProblems()
        # 同名参数不同方向各成一组（参数名同为 p 的三例以方向区组）
        by_target = {g["targetId"]: g["direction"] for g in groups}
        assert by_target == {
            "t0": "up",
            "t1": "down",
            "t2": "flat",
            "t3": "unknown",
            "t4": "unknown",
        }


class TestCountersAndPreservation:
    def test_hitRollbackCountersAndLastOutcome(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        gens = [
            _gen(1, observed={"hitRate": 0.5, "fixed": 1, "gain": 0.2}),
            _gen(2, status="rolledBack", observed={"rolledBack": True}),
            # 状态即回滚（A2 注记缺席也不漏计）
            _gen(3, status="rolledBack"),
            _gen(4, observed={}),
        ]
        groups = ProblemLedger(gens, ownerAgentId="agent-a").groupProblems()
        assert len(groups) == 1
        group = groups[0]
        assert group["rollbackCount"] == 2
        assert group["hitCount"] == 1
        assert group["lastOutcome"] == {}

    def test_failedAttemptsFullyPreserved(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger
        from neurova.evolution.rsi.gate_verdict import GateVerdict

        rejected = _gen(
            2,
            status="rejected",
            rationale="被拒的尝试",
            decision=DecisionRef(kind="rejected", reason="门禁未过"),
            verdicts={"G1": GateVerdict.failed("契约违背")},
            predicted=["s.p"],
            observed={"missed": ["s.p"]},
        )
        groups = ProblemLedger(
            [_gen(1), rejected], ownerAgentId="agent-a"
        ).groupProblems()
        attempts = groups[0]["attempts"]
        assert len(attempts) == 2
        failed = attempts[1]
        assert failed["status"] == "rejected"
        assert failed["rationale"] == "被拒的尝试"
        assert failed["decision"] == {
            "kind": "rejected",
            "approver": "",
            "reason": "门禁未过",
        }
        assert failed["verdict"] == {"G1": "failed"}
        assert failed["predictedTargets"] == ["s.p"]
        assert failed["observedOutcome"] == {"missed": ["s.p"]}


class TestReadoutForPrompt:
    def test_readoutBoundedWithTruncationMarker(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        gens = [
            _gen(i + 1, ref=f"p{i}: 1 -> 2", targetId=f"t{i}")
            for i in range(6)
        ]
        ledger = ProblemLedger(gens, ownerAgentId="agent-a")
        full = ledger.readoutForPrompt(100000)
        assert "…（截断）" not in full
        bounded = ledger.readoutForPrompt(80)
        assert len(bounded) <= 80
        assert bounded.endswith("…（截断）")

    def test_readoutOrderingRollbackDescThenRecentFailure(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        gens = [
            # E：无失败（回滚 0，最近失败不存在）
            _gen(1, ref="e: 1 -> 2", targetId="tE"),
            # C：回滚 0 但最近失败是 gen9（rejected）
            _gen(9, ref="c: 1 -> 2", targetId="tC", status="rejected"),
            # A：回滚 2
            _gen(3, ref="a: 1 -> 2", targetId="tA",
                 status="rolledBack", observed={"rolledBack": True}),
            _gen(4, ref="a: 1 -> 3", targetId="tA",
                 status="rolledBack", observed={"rolledBack": True}),
            # D：回滚 0，最近失败是 gen6（较旧于 C）
            _gen(6, ref="d: 1 -> 2", targetId="tD", status="rejected"),
            # B：回滚 1
            _gen(7, ref="b: 1 -> 2", targetId="tB",
                 status="rolledBack", observed={"rolledBack": True}),
        ]
        ledger = ProblemLedger(gens, ownerAgentId="agent-a")
        order = [g["targetId"] for g in ledger.groupProblems()]
        assert order == ["tA", "tB", "tC", "tD", "tE"]

    def test_emptyThreeStatesNoRaise(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        empty = ProblemLedger([], ownerAgentId="agent-a")
        assert empty.groupProblems() == []
        assert empty.readoutForPrompt(200) == ""
        assert empty.excludedLegacy == 0

        all_unowned = ProblemLedger(
            [_gen(1, owner=""), _gen(2, owner="")], ownerAgentId="agent-a"
        )
        assert all_unowned.groupProblems() == []
        assert all_unowned.readoutForPrompt(200) == ""
        assert all_unowned.excludedLegacy == 2

        all_foreign = ProblemLedger(
            [_gen(1, owner="agent-b")], ownerAgentId="agent-a"
        )
        assert all_foreign.groupProblems() == []
        assert all_foreign.readoutForPrompt(200) == ""

    def test_maxCharsMustBePositive(self):
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        ledger = ProblemLedger([_gen(1)], ownerAgentId="agent-a")
        with pytest.raises(ValueError):
            ledger.readoutForPrompt(0)
        with pytest.raises(ValueError):
            ledger.readoutForPrompt(-1)


class TestRealLedgerChain:
    def test_realLedgerEndToEnd(self, tmp_path):
        """真账本链路：开代→判据→裁决→拒账→注记→listAll→投影全字段咬合。"""
        from neurova.evolution.rsi.problem_ledger import ProblemLedger

        ledger = GenerationLedger(statePath=tmp_path / "gen.json")
        gen = ledger.openGeneration(
            parentNo=None,
            signals=[],
            changes=[
                ChangeRef(
                    targetId="rsi.parameterFamily",
                    kind="parameter",
                    ref="p.threshold: 1 -> 2",
                    rationale="梯度尝试",
                    predictedTargets=["s.p"],
                )
            ],
            basisCommit="abc1234",
            roundNo=1,
            ownerAgentId="agent-a",
        )
        ledger.recordVerdicts(
            gen.generationNo, {"G1": {"state": "failed", "reason": "契约违背"}}
        )
        # recordDecision(rejected) 即拒绝落账写点（内部自带 markRejected 转移）
        ledger.recordDecision(
            gen.generationNo, {"kind": "rejected", "reason": "门禁未过"}
        )
        ledger.annotateAttemptOutcome(
            gen.generationNo, 0, {"missed": ["s.p"], "rolledBack": False}
        )

        groups = ProblemLedger(
            ledger.listAll(), ownerAgentId="agent-a"
        ).groupProblems()
        assert len(groups) == 1
        group = groups[0]
        assert (group["parameter"], group["direction"]) == ("p.threshold", "up")
        attempt = group["attempts"][0]
        assert attempt["generationNo"] == gen.generationNo
        assert attempt["status"] == "rejected"
        assert attempt["verdict"] == {"G1": "failed"}
        assert attempt["decision"]["reason"] == "门禁未过"
        assert attempt["observedOutcome"] == {
            "missed": ["s.p"],
            "rolledBack": False,
        }
        assert group["rollbackCount"] == 0

        # 他 agent 的真账本世代不进本 agent 投影
        other = GenerationLedger(statePath=tmp_path / "other.json")
        other.openGeneration(
            parentNo=None,
            signals=[],
            changes=[ChangeRef(
                targetId="rsi.parameterFamily",
                kind="parameter",
                ref="p.threshold: 1 -> 2",
                rationale="他 agent 的尝试",
            )],
            basisCommit="abc1234",
            roundNo=1,
            ownerAgentId="agent-b",
        )
        mixed = ProblemLedger(
            ledger.listAll() + other.listAll(), ownerAgentId="agent-a"
        )
        assert mixed.excludedLegacy == 0
        assert [
            a["rationale"]
            for g in mixed.groupProblems()
            for a in g["attempts"]
        ] == ["梯度尝试"]
