# -*- coding: utf-8 -*-
"""P4-1 多臂联合世代判据（Harness^N §3.2）。

钉住：
1. 参数 + 文本 + 代码候选可打进**同一个世代**，谱系按各自 kind/targetId 落账；
2. 文本臂用冻结评测证据绑定 G0/G2/G3（无 run_id/有例级回归 → 世代拒绝）；
3. 同技能冲突候选拆到后续计划，不静默丢；未知 L2 目标不入代；
4. 联合门禁拒绝 → autoApplyAllowed=False（参数/两臂都不落地）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.evolution.rsi.gate_verdict import (
    STATE_FAILED,
    STATE_PASSED,
    STATE_UNEVIDENCED,
    GateVerdict,
)
from neurova.evolution.harnessn.planner import ArmChange
from neurova.evolution.rsi.generation_ledger import GenerationLedger, GenerationStatus
from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
from neurova.evolution.rsi.shadow_verify import ShadowRunResult
from neurova.evolution.rsi.survival_probe import CRITERION_ORDER
from neurova.evolution.rsi.target_registry import EvolutionTargetRegistry

PATCH_TARGET = "neurova/context/rules_sections.py"


@pytest.fixture(autouse=True)
def _fakeSkillLibrary(monkeypatch):
    """文本基线新鲜度现查：桩技能库当前正文 = 提案基线。"""

    class _Library:
        def get_skill_info(self, skillId):
            return {
                "manifest": {"config": {"context_template": "baseline body"}},
                "version": "1.0.0",
            }

    monkeypatch.setattr(
        "neurova.skills.library_service.agentLibrary", lambda agentId: _Library()
    )


class _StubShadow:
    def __init__(self, *, state: str = STATE_PASSED):
        self._state = state
        self.verifiedKinds: list = []

    def _verdict(self, name: str) -> GateVerdict:
        if self._state == STATE_PASSED:
            return GateVerdict.passed(f"{name} 通过（桩）")
        return GateVerdict.failed(f"{name} 失败（桩）")

    def verify(self, change) -> ShadowRunResult:
        self.verifiedKinds.append(change.kind)
        verdicts = {name: self._verdict(name) for name in CRITERION_ORDER}
        verdicts["parameterApply"] = self._verdict("parameterApply")
        if change.kind == "patch":
            verdicts["patchApply"] = self._verdict("patchApply")
        verdicts["g2Business"] = self._verdict("g2Business")
        verdicts["g3Regression"] = self._verdict("g3Regression")
        states = [v.state for v in verdicts.values()]
        overall = STATE_FAILED if STATE_FAILED in states else STATE_PASSED
        return ShadowRunResult(
            changeId=change.changeId,
            kind=change.kind,
            verdicts=verdicts,
            overall=overall,
            durationMs=0,
            dataRoot="/tmp/stub",
            workspace="stub",
        )


def _orch(stub=None) -> GenerationOrchestrator:
    return GenerationOrchestrator(
        rsiOrchestrator=SimpleNamespace(agent_id="joint-agent"),
        shadowVerify=stub or _StubShadow(),
        ledger=GenerationLedger(),
        registry=EvolutionTargetRegistry(),
    )


def _parameterOpt():
    return {
        "system": "tool_memory",
        "parameter": "tool_memory.success_bonus",
        "current_value": 0.1,
        "new_value": 0.2,
        "reason": "P4 test",
    }


def _textCandidate(candidateId="evo-1", *, skillId="demo", **evidence):
    payload = {
        "run_id": "run-1",
        "baseline_text": "baseline body",
        "holdout_improvement": 0.25,
        "case_gate_regressions": [],
        "requires_manual_review": False,
    }
    payload.update(evidence)
    return {
        "candidateId": candidateId,
        "source": "eval",
        "kind": "text",
        "skillId": skillId,
        "payload": payload,
    }


def _patchCandidate(candidateId="prop-1", *, targetFile=PATCH_TARGET):
    return {
        "candidateId": candidateId,
        "source": "external",
        "kind": "patch",
        "targetFile": targetFile,
        "content": "--- a/x\n+++ b/x\n",
    }


def testThreeArmsPackIntoOneGenerationWithUnifiedLineage():
    orch = _orch()
    gen = orch.onMultiArmProposals(
        roundNo=1,
        feedbackSignals={},
        optimizations=[_parameterOpt()],
        armCandidates=[_textCandidate(), _patchCandidate()],
    )

    assert gen is not None
    assert gen.status == GenerationStatus.GATED.value
    assert [change.kind for change in gen.changes] == ["parameter", "text", "patch"]
    assert gen.changes[1].targetId == "skill:demo"
    assert gen.changes[2].targetId == "l2.promptCompiler"
    assert "armBundle" in {signal.kind for signal in gen.signals}
    plan = orch.jointPlanForRound(1)
    assert plan["arms"] == ["parameter", "text", "patch"]
    assert plan["primaryCandidateIds"] == ["evo-1", "prop-1"]
    shadow = orch._roundShadow[1]
    assert shadow["gen-r1-2"].kind == "text"
    assert shadow["gen-r1-2"].verdicts["textApply"].state == STATE_PASSED
    assert shadow["gen-r1-3"].kind == "patch"


def testTextWithoutRunEvidenceRejectsWholeGeneration():
    orch = _orch()
    gen = orch.onMultiArmProposals(
        roundNo=2,
        feedbackSignals={},
        optimizations=[_parameterOpt()],
        armCandidates=[_textCandidate(run_id="")],
    )

    assert gen is not None
    assert gen.status == GenerationStatus.REJECTED.value
    assert gen.verdicts["g0"].state == STATE_FAILED
    assert orch.autoApplyAllowed(2) is False


def testStaleTextBaselineRejectsGeneration():
    orch = _orch()
    gen = orch.onMultiArmProposals(
        roundNo=10,
        feedbackSignals={},
        optimizations=[],
        armCandidates=[_textCandidate(baseline_text="old body")],
    )
    assert gen.status == GenerationStatus.REJECTED.value
    assert gen.verdicts["g0"].state == STATE_FAILED


def testCaseRegressionInTextRejectsGeneration():
    orch = _orch()
    gen = orch.onMultiArmProposals(
        roundNo=3,
        feedbackSignals={},
        optimizations=[_parameterOpt()],
        armCandidates=[_textCandidate(case_gate_regressions=["case-7"])],
    )
    assert gen.status == GenerationStatus.REJECTED.value
    assert gen.verdicts["g3"].state == STATE_FAILED


def testConflictDeferredAndUnknownTargetSkipped():
    orch = _orch()
    gen = orch.onMultiArmProposals(
        roundNo=4,
        feedbackSignals={},
        optimizations=[_parameterOpt()],
        armCandidates=[
            _textCandidate("evo-1"),
            _patchCandidate("prop-1"),
            _textCandidate("evo-2"),
            _patchCandidate("prop-2", targetFile="neurova/not_registered.py"),
        ],
    )

    assert gen is not None
    assert [change.kind for change in gen.changes] == ["parameter", "text", "patch"]
    plan = orch.jointPlanForRound(4)
    assert plan["deferredCandidateIds"] == ["evo-2"]
    assert plan["skippedCandidateIds"] == ["prop-2"]
    assert plan["planCount"] == 2


def testShadowFailureInPatchRejectsJointGeneration():
    orch = _orch(_StubShadow(state=STATE_FAILED))
    gen = orch.onMultiArmProposals(
        roundNo=5,
        feedbackSignals={},
        optimizations=[_parameterOpt()],
        armCandidates=[_textCandidate(), _patchCandidate()],
    )
    assert gen.status == GenerationStatus.REJECTED.value
    assert orch.autoApplyAllowed(5) is False


def testNonParameterGenerationSettlesDeployedOnArmApply():
    orch = _orch()
    gen = orch.onMultiArmProposals(
        roundNo=6,
        feedbackSignals={},
        optimizations=[],
        armCandidates=[_textCandidate()],
    )
    assert gen is not None and gen.status == GenerationStatus.GATED.value

    settled = orch.onArmApplyOutcome(
        roundNo=6,
        applied=[{"source": "eval", "candidate_id": "evo-1"}],
        failed=[],
        approver="auto:rsi:phase2",
    )

    assert settled is not None
    assert settled.status == GenerationStatus.DEPLOYED.value
    assert settled.decision is not None and settled.decision.kind == "auto"
    assert "非参数臂" in settled.deployment.canaryConclusion
    assert "无参数金丝雀" in settled.deployment.canaryConclusion
    assert [item["candidate_id"] for item in settled.armApplications] == ["evo-1"]


def testMixedGenerationWaitsForParameterSettlement():
    orch = _orch()
    gen = orch.onMultiArmProposals(
        roundNo=7,
        feedbackSignals={},
        optimizations=[_parameterOpt()],
        armCandidates=[_textCandidate()],
    )
    assert gen.status == GenerationStatus.GATED.value

    settled = orch.onArmApplyOutcome(
        roundNo=7,
        applied=[{"source": "eval", "candidate_id": "evo-1"}],
        failed=[],
        approver="auto:rsi:phase2",
    )

    assert settled is not None
    assert settled.status == GenerationStatus.GATED.value, "参数臂未结算前不得晋升"
    assert settled.decision is None
    assert [item["candidate_id"] for item in settled.armApplications] == ["evo-1"], (
        "混合世代的文本应用必须登记，供参数金丝雀回滚联动"
    )


def testArmApplyFailureRejectsGeneration():
    orch = _orch()
    orch.onMultiArmProposals(
        roundNo=8,
        feedbackSignals={},
        optimizations=[],
        armCandidates=[_textCandidate()],
    )
    settled = orch.onArmApplyOutcome(
        roundNo=8,
        applied=[],
        failed=[{"source": "eval", "candidate_id": "evo-1", "reason": "decide_failed"}],
        approver="auto:rsi:phase2",
    )
    assert settled.status == GenerationStatus.REJECTED.value
    assert "decide_failed" in settled.decision.reason


def testCanaryRollbackFailsClosedWhenArmRollbackFails(monkeypatch):
    from neurova.evolution.rsi.generation_ledger import DecisionRef

    orch = _orch()
    gen = orch._ledger.openGeneration(None, [], [], "abc1234", roundNo=9)
    orch._ledger.recordVerdicts(gen.generationNo, {"g0": GateVerdict.passed("ok")})
    orch._ledger.recordVerdicts(gen.generationNo, {"overall": GateVerdict.passed("ok")})
    orch._ledger.recordDecision(gen.generationNo, DecisionRef(kind="auto"))
    canary = orch._ledger.get(gen.generationNo)
    assert canary.status == GenerationStatus.CANARY.value

    monkeypatch.setattr(
        orch, "_rollbackArmApplications", lambda generation: "text evo-1: 工件缺失"
    )
    settled = orch._executeCanaryRollback(
        9, {"snapshot": {}, "parentNo": None}, canary, "测试越界"
    )

    assert settled.status == GenerationStatus.REJECTED.value
    assert "臂回滚=text evo-1: 工件缺失" in settled.decision.reason


# ── T1：文本隔离执行面接入联合世代（_textEvidenceResult） ──────────────────


def _textArm(**evidence) -> ArmChange:
    payload = {
        "run_id": "run-1",
        "baseline_text": "baseline body",
        "holdout_improvement": 0.25,
        "case_gate_regressions": [],
        "requires_manual_review": False,
    }
    payload.update(evidence)
    return ArmChange(
        candidateId="evo-1",
        source="eval",
        kind="text",
        targetKey="skill:demo",
        payload={
            "candidateId": "evo-1",
            "source": "eval",
            "kind": "text",
            "skillId": "demo",
            "payload": payload,
        },
    )


def _fakeShadow(monkeypatch, measured, *, cases=None):
    monkeypatch.setattr(
        "neurova.evolution.harnessn.text_shadow.goldenCasesForSkill",
        lambda skillId, limit=None: (
            cases if cases is not None else [{"task_input": "t1", "expected_behavior": "r1"}]
        ),
    )
    monkeypatch.setattr(
        "neurova.evolution.harnessn.text_shadow.run_text_shadow",
        lambda **_kwargs: dict(measured),
    )


def testTextShadowMeasuredDrivesBusinessAndRegressionGates(monkeypatch):
    _fakeShadow(
        monkeypatch,
        {
            "status": "measured",
            "cases": 2,
            "baselineScore": 0.4,
            "candidateScore": 0.7,
            "improvement": 0.3,
            "caseRegressions": [],
            "unevidencedCases": [],
            "evalErrors": 0,
            "caseAllowance": 1,
            "executorKind": "simulated",
        },
    )
    orch = _orch()

    result = orch._textEvidenceResult("gen-r1-1", _textArm(candidate_text="candidate body"))

    assert result.verdicts["textShadow"].state == STATE_PASSED
    assert result.verdicts["g2Business"].state == STATE_PASSED
    assert result.verdicts["g3Regression"].state == STATE_PASSED
    assert result.verdicts["g2Business"].evidence["executor_kind"] == "simulated"


def testTextShadowCaseRegressionFailsRegressionGate(monkeypatch):
    _fakeShadow(
        monkeypatch,
        {
            "status": "measured",
            "cases": 3,
            "improvement": 0.3,
            "caseRegressions": ["t1", "t2"],
            "unevidencedCases": [],
            "evalErrors": 0,
            "caseAllowance": 1,
            "executorKind": "simulated",
        },
    )
    orch = _orch()

    result = orch._textEvidenceResult("gen-r1-1", _textArm(candidate_text="candidate body"))

    assert result.verdicts["textShadow"].state == STATE_PASSED
    assert result.verdicts["g3Regression"].state == STATE_FAILED
    assert result.overall == STATE_FAILED


def testTextShadowFailureIsFailClosed(monkeypatch):
    _fakeShadow(monkeypatch, {"status": "failed", "reason": "超时"})
    orch = _orch()

    result = orch._textEvidenceResult("gen-r1-1", _textArm(candidate_text="candidate body"))

    assert result.verdicts["textShadow"].state == STATE_FAILED
    assert result.verdicts["g2Business"].state == STATE_UNEVIDENCED
    assert result.verdicts["g3Regression"].state == STATE_UNEVIDENCED


def testNoGoldenFallsBackToFrozenEvidence(monkeypatch):
    _fakeShadow(monkeypatch, {"status": "measured"}, cases=[])
    orch = _orch()

    result = orch._textEvidenceResult("gen-r1-1", _textArm(candidate_text="candidate body"))

    assert "textShadow" not in result.verdicts, "无 golden 时不追加影子判据"
    assert result.verdicts["g2Business"].state == STATE_PASSED, "冻结证据路径照旧生效"
    assert result.verdicts["g3Regression"].state == STATE_PASSED


def testTextShadowSwitchOffKeepsFrozenEvidence(monkeypatch):
    monkeypatch.setenv("NEUROVA_TEXT_SHADOW", "0")

    def _failRun(**_kwargs):
        raise AssertionError("开关关闭时不得跑影子")

    monkeypatch.setattr(
        "neurova.evolution.harnessn.text_shadow.run_text_shadow", _failRun
    )
    orch = _orch()

    result = orch._textEvidenceResult("gen-r1-1", _textArm(candidate_text="candidate body"))

    assert "textShadow" not in result.verdicts
    assert result.verdicts["g2Business"].state == STATE_PASSED
