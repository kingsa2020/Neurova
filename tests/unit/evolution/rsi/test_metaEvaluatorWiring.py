# -*- coding: utf-8 -*-
"""MetaEvaluator 接入 RSI 代际循环（2026-12-10 裁定）的接线判据。

链路：GenerationOrchestrator.metaAdjustment() 读世代账本 + 当前策略台账 →
MetaEvaluator.evaluateAndPropose() → 人工批准 applyMetaAdjustment() →
EvolutionPolicyLedger 新版本入账。批准后下一次提议以新版本为基线。
"""

from __future__ import annotations

import pytest

from neurova.evolution.rsi.gate_verdict import GateVerdict
from neurova.evolution.rsi.generation_ledger import ChangeRef, EvolutionGeneration
from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
from neurova.evolution.rsi.policy import (
    EvolutionPolicy,
    get_shared_policy_ledger,
    reset_shared_policy_ledger,
)


class _LedgerStub:
    """只实现 metaAdjustment 消费的读面（listAll）；对象是真实 EvolutionGeneration。"""

    def __init__(self, generations):
        self._generations = list(generations)

    def listAll(self):
        return list(self._generations)


def _verdict(state: str) -> GateVerdict:
    if state == "passed":
        return GateVerdict.passed("测试判据通过")
    if state == "failed":
        return GateVerdict.failed("测试判据失败")
    return GateVerdict.unevidenced("测试判据无证据")


def _gen(no: int, *, kinds=("parameter",), status="deployed",
         survival="passed", overall="passed") -> EvolutionGeneration:
    return EvolutionGeneration(
        generationNo=no,
        parentNo=None,
        basisCommit="abc1234",
        createdAt=f"2026-11-22T00:00:{no:02d}+00:00",
        changes=[
            ChangeRef(targetId=f"t{no}.{i}", kind=k, ref=f"c{no}-{i}",
                      rationale="测试候选")
            for i, k in enumerate(kinds)
        ],
        verdicts={"g0": _verdict(survival), "overall": _verdict(overall)},
        status=status,
    )


def _sufficientGens():
    """3 代 rsi 全存活 + 1 代 eval 失败：rsi 存活率 1.0 显著高于 eval 0.0。"""
    return [_gen(1), _gen(2), _gen(3),
            _gen(4, kinds=("text",), status="rejected",
                 survival="failed", overall="failed")]


@pytest.fixture(autouse=True)
def _policyLedger(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_EVOLUTION_POLICY", str(tmp_path / "policy.json"))
    reset_shared_policy_ledger()
    yield
    reset_shared_policy_ledger()


def _orchestrator(generations):
    return GenerationOrchestrator(ledger=_LedgerStub(generations))


def testMetaAdjustmentConsumesGenerationLedger():
    adjustment = _orchestrator(_sufficientGens()).metaAdjustment()
    assert adjustment.applied is True
    assert adjustment.baseVersion == "P_0"
    assert adjustment.newVersion == "P_1"
    assert adjustment.proposedPolicy is not None
    assert adjustment.proposedPolicy.sourceWeights["rsi"] > \
        EvolutionPolicy.default().sourceWeights["rsi"]
    # 两个空转件转正：strategyComparison / deploymentAmortization 读数进 evidence
    assert "strategyComparison" in adjustment.evidence
    assert "deploymentAmortization" in adjustment.evidence


def testApprovedAdjustmentRegistersAndBecomesNextBase():
    orch = _orchestrator(_sufficientGens())
    result = orch.applyMetaAdjustment(approver="admin")
    assert result["applied"] is True
    assert result["newVersion"] == "P_1"

    latest = get_shared_policy_ledger().latest()
    assert latest is not None
    assert latest["version"] == "P_1"
    assert latest["policy"] == result["proposedPolicy"]

    # 下一次提议以新入账版本为基线（反馈闭环，而不是每次从 P_0 重来）
    again = orch.metaAdjustment()
    assert again.baseVersion == "P_1"
    assert again.newVersion == "P_2"


def testApproveWithoutCandidateIsRejected():
    orch = _orchestrator([_gen(1)])  # 世代数不足
    result = orch.applyMetaAdjustment(approver="admin")
    assert result["applied"] is False
    assert "世代数" in result["reason"]
    assert get_shared_policy_ledger().latest() is None, "无候选不得入账"


def testApproveWithoutApproverIsRejected():
    orch = _orchestrator(_sufficientGens())
    result = orch.applyMetaAdjustment(approver="")
    assert result["applied"] is False
    assert get_shared_policy_ledger().latest() is None, "无人批准不得入账"


class _PhaseController:
    def __init__(self, phase: int) -> None:
        self.phase = int(phase)

    def get_current_phase(self) -> int:
        return self.phase


class _RsiHost:
    def __init__(self, phase: int) -> None:
        self.deployment_controller = _PhaseController(phase)


def testAutoApplyRequiresFullAutoPhase():
    """免人工调参硬门：phase 3 拒绝、phase 4 入账且摘要标注自动档。"""
    gens = _sufficientGens()
    orch = GenerationOrchestrator(ledger=_LedgerStub(gens),
                                  rsiOrchestrator=_RsiHost(3))
    blocked = orch.autoApplyMetaAdjustment()
    assert blocked["applied"] is False
    assert "AUTO_APPLY_MIN_PHASE" in blocked["reason"]
    assert get_shared_policy_ledger().latest() is None

    orch._rsi.deployment_controller.phase = 4
    applied = orch.autoApplyMetaAdjustment()
    assert applied["applied"] is True
    assert applied["newVersion"] == "P_1"
    latest = get_shared_policy_ledger().latest()
    assert latest["version"] == "P_1"
    summary = latest["summary"]
    assert "自动档" in summary and "phase=4" in summary
    # 人工批准与自动调参在账本摘要上可区分：自动档不带审批人署名
    assert "审批人" not in summary


def testAutoApplyWithoutCandidateDoesNotRegister():
    orch = GenerationOrchestrator(ledger=_LedgerStub([_gen(1)]),
                                  rsiOrchestrator=_RsiHost(4))
    result = orch.autoApplyMetaAdjustment()
    assert result["applied"] is False
    assert "世代数" in result["reason"]
    assert get_shared_policy_ledger().latest() is None


def _canaryGeneration():
    from neurova.evolution.rsi.generation_ledger import DecisionRef, GenerationLedger

    ledger = GenerationLedger()
    gen = ledger.openGeneration(None, [], [], "abc1234")
    ledger.recordVerdicts(gen.generationNo, {"g0": GateVerdict.passed("存活")})
    ledger.recordVerdicts(gen.generationNo, {"overall": GateVerdict.passed("门禁过")})
    ledger.recordDecision(gen.generationNo, DecisionRef(kind="auto"))
    return ledger, ledger.get(gen.generationNo)


def testPromotionTerminalFiresAutoMetaHook(monkeypatch):
    ledger, gen = _canaryGeneration()
    orch = GenerationOrchestrator(ledger=ledger, rsiOrchestrator=_RsiHost(4))
    calls = []
    monkeypatch.setattr(orch, "autoApplyMetaAdjustment",
                        lambda: calls.append(1) or {"applied": False})
    orch._promoteCanary(1, {"windowSeconds": 0.1}, gen)
    assert calls == [1], "晋升终局必须触发元层自动调参挂点"


def testRollbackTerminalFiresAutoMetaHook(monkeypatch):
    ledger, gen = _canaryGeneration()
    orch = GenerationOrchestrator(ledger=ledger, rsiOrchestrator=_RsiHost(4))
    calls = []
    monkeypatch.setattr(orch, "autoApplyMetaAdjustment",
                        lambda: calls.append(1) or {"applied": False})
    orch._executeCanaryRollback(
        1, {"parentNo": None, "snapshot": {}}, gen, "u14 test")
    assert calls == [1], "回滚终局必须触发元层自动调参挂点"
