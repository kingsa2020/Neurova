# -*- coding: utf-8 -*-
"""RSI 自动应用臂：相位门控 + 证据硬门（eval 文本 / external 代码）。

用户 2026-12-11 裁定：RSI 的初衷是无人干预地朝更好方向进化。部署控制器的
阶段语义（phase 2/3/4 = 低/中/高风险自动）此前只被参数臂消费；本文件钉住
文本臂与代码臂接入同一套相位判据后仍然保留证据硬门——自动≠无条件：

1. 相位不足 → 一条也不应用，返回可归因理由；
2. phase 2 → 有评测 run 证据、非人工复核的 eval 文本提案自动 decide；
3. phase 3 → high 风险 external patch 仍拒绝；phase 4 → 自动 approve_and_apply；
4. requires_manual_review / 无评测 run（如采纳提案）/ 非 text·patch 类型不自动；
5. sourceWeights 决定跨臂应用顺序；每轮 external 至多 1 条；
6. 总开关关闭时全部不应用。
"""

from __future__ import annotations

import pytest

from neurova.evolution.eval.service import EvolutionProposal, SkillEvolutionService
from neurova.evolution.rsi.source_scheduler import SourceCandidate

AGENT = "autoArmAgent"


def _enableAuto(monkeypatch):
    import neurova.evolution.evolution_settings as settings

    monkeypatch.setattr(
        settings, "auto_apply_skill_evolution_enabled", lambda: True
    )


def _rsiAt(phase: int):
    from unittest.mock import MagicMock

    from neurova.evolution.rsi.orchestrator import RSIOrchestrator

    rsi = RSIOrchestrator(
        sleep_system=MagicMock(),
        emotion_system=MagicMock(),
        experience_system=MagicMock(),
        tool_memory_system=MagicMock(),
        agent_id=AGENT,
    )
    while rsi.deployment_controller.get_current_phase() < phase:
        rsi.deployment_controller.advance_phase()
    return rsi


def _seedEval(proposalId: str, *, runId: str = "run-1", manual: bool = False):
    service = SkillEvolutionService(AGENT)
    service._append_proposal(
        EvolutionProposal(
            proposal_id=proposalId,
            agent_id=AGENT,
            skill_id="auto_arm_skill",
            artifact_type="skill",
            baseline_text="baseline body",
            improved_text="improved body",
            run_id=runId,
            heldout_improvement=0.2,
            case_gate={"allowance": 0.0, "regressions": [], "unevidenced": []},
            requires_manual_review=manual,
        )
    )


def _seedExternal(
    rsi, *, target: str = "neurova/live_verify_dummy.py", executorId: str = ""
) -> str:
    proposer = rsi.self_improvement_proposer
    proposal = proposer.propose_pr_patch(
        target_file=target,
        patch_content="--- a/x\n+++ b/x\n",
        description="auto arm test patch",
    )
    if executorId:
        proposal.metadata = {"executor_id": executorId}
    proposer.submit_proposal(proposal)
    return proposal.proposal_id


def _recordDecide(monkeypatch, calls):
    def decide(self, proposalId, approve, registry=None, approver=""):
        calls.append(
            {
                "proposal_id": proposalId,
                "approve": approve,
                "approver": approver,
                "registry": registry,
            }
        )
        return True

    monkeypatch.setattr(SkillEvolutionService, "decide", decide)


def _recordApply(rsi, monkeypatch, calls):
    def apply(proposalId, approver, tool_sequence=None):
        calls.append({"proposal_id": proposalId, "approver": approver})
        from neurova.evolution.rsi.self_improvement_proposer import ApplyResult

        return ApplyResult(success=True, snapshot_id="snap-live")

    monkeypatch.setattr(rsi.self_improvement_proposer, "approve_and_apply", apply)


def _weights(monkeypatch, weights):
    import neurova.evolution.rsi.policy_runtime as runtime

    monkeypatch.setattr(runtime, "activeSourceWeights", lambda: dict(weights))


def testPhaseBelowAutonomyAppliesNothing(monkeypatch):
    _enableAuto(monkeypatch)
    rsi = _rsiAt(1)
    _seedEval("evo-below-phase")
    calls: list = []
    _recordDecide(monkeypatch, calls)

    outcome = rsi.autoApplyArms()

    assert outcome["reason"] == "phase_below_autonomy"
    assert outcome["applied"] == []
    assert calls == []


def testPhaseTwoAutoAppliesOnlyEvidencedText(monkeypatch):
    _enableAuto(monkeypatch)
    _weights(monkeypatch, {"rsi": 1 / 3, "eval": 1 / 3, "external": 1 / 3})
    rsi = _rsiAt(2)
    _seedEval("evo-auto")
    _seedEval("evo-manual", manual=True)
    _seedEval("evo-adoption", runId="")
    calls: list = []
    _recordDecide(monkeypatch, calls)

    outcome = rsi.autoApplyArms()

    assert [call["proposal_id"] for call in calls] == ["evo-auto"]
    assert calls[0]["approver"] == "auto:rsi:phase2"
    assert [item["candidate_id"] for item in outcome["applied"]] == ["evo-auto"]
    reasons = {item["candidate_id"]: item["reason"] for item in outcome["skipped"]}
    assert reasons["evo-manual"] == "requires_manual_review"
    assert reasons["evo-adoption"] == "no_eval_run_evidence"


def testExternalPatchWaitsForPhaseFour(monkeypatch):
    _enableAuto(monkeypatch)
    _weights(monkeypatch, {"rsi": 0.0, "eval": 0.0, "external": 1.0})
    rsi = _rsiAt(3)
    proposalId = _seedExternal(rsi)
    calls: list = []
    _recordApply(rsi, monkeypatch, calls)

    blocked = rsi.autoApplyArms()
    assert blocked["applied"] == []
    assert calls == []
    reasons = {item["candidate_id"]: item["reason"] for item in blocked["skipped"]}
    assert reasons[proposalId] == "phase_below_high"

    rsi.deployment_controller.advance_phase()
    applied = rsi.autoApplyArms()
    assert [call["proposal_id"] for call in calls] == [proposalId]
    assert calls[0]["approver"] == "auto:rsi:phase4"
    assert [item["candidate_id"] for item in applied["applied"]] == [proposalId]


def testSourceWeightsOrderAndExternalRoundCap(monkeypatch):
    _enableAuto(monkeypatch)
    _weights(monkeypatch, {"rsi": 0.0, "eval": 0.1, "external": 0.9})
    rsi = _rsiAt(4)
    _seedEval("evo-w1")
    _seedEval("evo-w2")
    first = _seedExternal(rsi, target="neurova/live_verify_dummy.py")
    second = _seedExternal(rsi, target="neurova/live_verify_dummy2.py")
    evalCalls: list = []
    externalCalls: list = []
    _recordDecide(monkeypatch, evalCalls)
    _recordApply(rsi, monkeypatch, externalCalls)

    outcome = rsi.autoApplyArms()

    assert outcome["applied"], "相位门控满足时必须有应用"
    assert outcome["applied"][0]["source"] == "external", "external 权重 0.9 应排在前面"
    appliedExternal = [item for item in outcome["applied"] if item["source"] == "external"]
    assert len(appliedExternal) == 1, "每轮 external 至多 1 条"
    assert len(externalCalls) == 1
    assert {first, second} >= {item["candidate_id"] for item in appliedExternal}
    assert any(
        item["reason"] == "external_round_cap" for item in outcome["skipped"]
    )
    assert len(outcome["applied"]) <= 3


def testMasterSwitchOffAppliesNothing(monkeypatch):
    import neurova.evolution.evolution_settings as settings

    monkeypatch.setattr(
        settings, "auto_apply_skill_evolution_enabled", lambda: False
    )
    rsi = _rsiAt(4)
    _seedEval("evo-switch-off")
    calls: list = []
    _recordDecide(monkeypatch, calls)

    outcome = rsi.autoApplyArms()

    assert outcome["reason"] == "auto_apply_disabled"
    assert calls == []


def testEligibilityPolicyKeepsEvidenceHardGates():
    from neurova.evolution.rsi.auto_apply_policy import (
        evalAutoEligibility,
        externalAutoEligibility,
    )

    ok, reason = evalAutoEligibility(
        {"run_id": "run-1", "requires_manual_review": True}
    )
    assert not ok and reason == "requires_manual_review"
    ok, reason = evalAutoEligibility({"run_id": ""})
    assert not ok and reason == "no_eval_run_evidence"
    ok, reason = evalAutoEligibility({"run_id": "run-1"})
    assert not ok and reason == "no_holdout_evidence"
    ok, reason = evalAutoEligibility(
        {"run_id": "run-1", "holdout_improvement": 0.0}
    )
    assert not ok and reason == "no_positive_holdout_gain"
    assert evalAutoEligibility(
        {"run_id": "run-1", "holdout_improvement": 0.2}
    ) == (True, "")

    phase3 = {"low": True, "medium": True, "high": False}
    ok, reason = externalAutoEligibility(
        {"kind": "patch", "risk_level": "high"},
        phase=3,
        canAutoExecute=lambda risk: phase3.get(risk, False),
    )
    assert not ok and reason == "phase_below_high"
    ok, _ = externalAutoEligibility(
        {"kind": "patch", "risk_level": "high"},
        phase=4,
        canAutoExecute=lambda risk: True,
    )
    assert ok
    ok, reason = externalAutoEligibility(
        {"kind": "skill", "risk_level": "low"},
        phase=4,
        canAutoExecute=lambda risk: True,
    )
    assert not ok and reason == "kind_not_auto_applicable"


def testIterationCallsAutoApplyArmsAndReturnsReadout(monkeypatch):
    rsi = _rsiAt(0)
    sentinel = {"phase": 0, "reason": "wired"}
    called: list = []

    def fakeAutoApply():
        called.append(True)
        return sentinel

    monkeypatch.setattr(rsi, "autoApplyArms", fakeAutoApply)
    result = rsi.run_iteration()

    assert called == [True]
    assert result["auto_arms"] == sentinel


def testStatusExposesAutoArmsReadout(monkeypatch):
    _enableAuto(monkeypatch)
    rsi = _rsiAt(1)
    assert rsi.get_status()["auto_arms"] is None
    outcome = rsi.autoApplyArms()
    assert outcome["reason"] == "phase_below_autonomy"
    assert rsi.get_status()["auto_arms"]["reason"] == "phase_below_autonomy"


def testNotifyGenerationRoundPacksEligibleTextArm(monkeypatch):
    """P4-1：自动臂资格候选与参数一起交给多臂打包入口。"""
    _enableAuto(monkeypatch)
    rsi = _rsiAt(2)
    _seedEval("evo-pack")

    class _Gen:
        def __init__(self):
            self.calls: list = []

        def onMultiArmProposals(self, **kwargs):
            self.calls.append(kwargs)
            return object()

        def jointPlanForRound(self, roundNo):
            return {
                "round": roundNo,
                "planCount": 1,
                "arms": ["text"],
                "primaryCandidateIds": ["evo-pack"],
                "deferredCandidateIds": [],
                "skippedCandidateIds": [],
                "conflicts": [],
            }

    fake = _Gen()
    rsi.generationOrchestrator = fake

    rsi._notifyGenerationRound({}, [], {"status": "converged"})

    assert len(fake.calls) == 1
    armCandidates = fake.calls[0]["armCandidates"]
    assert [item["candidateId"] for item in armCandidates] == ["evo-pack"]
    assert armCandidates[0]["kind"] == "text"
    assert rsi._lastJointPlan["primaryCandidateIds"] == ["evo-pack"]


def testAutoApplyArmsRespectsJointGenerationRejection(monkeypatch):
    from types import SimpleNamespace

    _enableAuto(monkeypatch)
    _weights(monkeypatch, {"rsi": 1 / 3, "eval": 1 / 3, "external": 1 / 3})
    rsi = _rsiAt(2)
    _seedEval("evo-joint")
    calls: list = []
    _recordDecide(monkeypatch, calls)

    class _Gen:
        def generationForRound(self, roundNo):
            return SimpleNamespace(status="rejected")

    rsi.generationOrchestrator = _Gen()
    rsi._lastJointPlan = {
        "round": 1,
        "primaryCandidateIds": ["evo-joint"],
        "deferredCandidateIds": [],
        "skippedCandidateIds": [],
    }

    outcome = rsi.autoApplyArms()

    assert outcome["reason"] == "joint_generation_rejected"
    assert calls == []
    assert outcome["skipped"][0]["reason"] == "joint_generation_rejected"


def testAutoApplyArmsSkipsDeferredCandidate(monkeypatch):
    from types import SimpleNamespace

    _enableAuto(monkeypatch)
    _weights(monkeypatch, {"rsi": 1 / 3, "eval": 1 / 3, "external": 1 / 3})
    rsi = _rsiAt(2)
    _seedEval("evo-deferred")
    calls: list = []
    _recordDecide(monkeypatch, calls)

    class _Gen:
        def generationForRound(self, roundNo):
            return SimpleNamespace(status="gated")

    rsi.generationOrchestrator = _Gen()
    rsi._lastJointPlan = {
        "round": 1,
        "primaryCandidateIds": [],
        "deferredCandidateIds": ["evo-deferred"],
        "skippedCandidateIds": [],
    }

    outcome = rsi.autoApplyArms()

    assert calls == []
    reasons = {item["candidate_id"]: item["reason"] for item in outcome["skipped"]}
    assert reasons["evo-deferred"] == "deferred_by_conflict"


def testAutoApplyArmsSettlesJointGeneration(monkeypatch):
    from types import SimpleNamespace

    _enableAuto(monkeypatch)
    _weights(monkeypatch, {"rsi": 1 / 3, "eval": 1 / 3, "external": 1 / 3})
    rsi = _rsiAt(2)
    _seedEval("evo-settle")
    decideCalls: list = []
    _recordDecide(monkeypatch, decideCalls)
    settled: list = []

    class _Gen:
        def generationForRound(self, roundNo):
            return SimpleNamespace(status="gated")

        def onArmApplyOutcome(self, **kwargs):
            settled.append(kwargs)
            return SimpleNamespace(status="deployed")

    rsi.generationOrchestrator = _Gen()
    rsi._lastJointPlan = {
        "round": 1,
        "primaryCandidateIds": ["evo-settle"],
        "deferredCandidateIds": [],
        "skippedCandidateIds": [],
    }

    outcome = rsi.autoApplyArms()

    assert [call["proposal_id"] for call in decideCalls] == ["evo-settle"]
    assert len(settled) == 1
    assert settled[0]["applied"][0]["candidate_id"] == "evo-settle"
    assert settled[0]["approver"] == "auto:rsi:phase2"
    assert outcome["applied"][0]["candidate_id"] == "evo-settle"


def testExternalOrderingUsesCapabilityProfile(monkeypatch, tmp_path):
    """P4-2 前置：同源 external 候选按执行体历史存活率排序，结局回写画像。"""
    monkeypatch.setenv(
        "NEUROVA_EXECUTOR_CAPABILITY", str(tmp_path / "capability.json")
    )
    from neurova.evolution.harnessn.capability import (
        get_shared_capability_ledger,
        reset_shared_capability_ledger,
    )

    reset_shared_capability_ledger()
    ledger = get_shared_capability_ledger()
    for _ in range(3):
        ledger.recordOutcome("exec-good", survived=True)
        ledger.recordOutcome("exec-bad", survived=False)

    _enableAuto(monkeypatch)
    _weights(monkeypatch, {"rsi": 0.0, "eval": 0.0, "external": 1.0})
    rsi = _rsiAt(4)
    goodId = _seedExternal(
        rsi, target="neurova/live_verify_dummy.py", executorId="exec-good"
    )
    _seedExternal(
        rsi, target="neurova/live_verify_dummy2.py", executorId="exec-bad"
    )
    calls: list = []
    _recordApply(rsi, monkeypatch, calls)

    outcome = rsi.autoApplyArms()

    assert outcome["applied"][0]["candidate_id"] == goodId
    assert calls[0]["proposal_id"] == goodId
    record = next(
        item for item in ledger.readout() if item["executor_id"] == "exec-good"
    )
    assert record["attempts"] == 4, "成功应用必须回写能力画像"
    reset_shared_capability_ledger()
