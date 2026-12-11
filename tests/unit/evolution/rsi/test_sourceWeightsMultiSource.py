# -*- coding: utf-8 -*-
"""sourceWeights 完整多源：三臂候选调度判据（P3-2 后续）。

策略版本里的 ``sourceWeights``（rsi/eval/external 三路）要成为真实行为：
本文件钉住跨臂候选的加权调度——高权重臂先出且配额多、空臂份额归一回现存
各臂、容量足够时零权重臂不被饿死（权重管优先级，不制造丢失）。

另钉住收集器从三臂真实取数（RSI 参数臂待批提案 / eval 文本臂待审提案 /
external 代码臂 PR patch 待批提案），且只做**选择**：本模块不提供应用入口，
eval/external 的人工审批红线不因权重调度放宽。
"""

from __future__ import annotations

import pytest

from neurova.evolution.rsi.source_scheduler import (
    SourceCandidate,
    allocateSourceCandidates,
    normalizeSourceWeights,
)

SOURCE_KINDS = {"rsi": "parameter", "eval": "text", "external": "patch"}


def _candidates(source: str, count: int) -> list[SourceCandidate]:
    return [
        SourceCandidate(
            source=source,
            candidateId=f"{source}-{index}",
            kind=SOURCE_KINDS[source],
            payload={"index": index},
        )
        for index in range(count)
    ]


def testWeightsDriveOrderAndQuota():
    """权重 0.5/0.3/0.2 + 每臂 5 条 + 容量 10 → 配额 5/3/2，首条来自最高权重臂。"""
    candidates = (
        _candidates("rsi", 5) + _candidates("eval", 5) + _candidates("external", 5)
    )
    result = allocateSourceCandidates(
        candidates,
        {"rsi": 0.5, "eval": 0.3, "external": 0.2},
        limit=10,
    )
    assert result["quota"] == {"rsi": 5, "eval": 3, "external": 2}
    assert len(result["order"]) == 10
    assert result["order"][0].source == "rsi"


def testDifferentWeightsChangeSelection():
    """同一批候选、不同权重 → 调度顺序/配额真实变化（权重不是摆设）。"""
    candidates = (
        _candidates("rsi", 5) + _candidates("eval", 5) + _candidates("external", 5)
    )
    rsiHeavy = allocateSourceCandidates(
        candidates, {"rsi": 0.8, "eval": 0.1, "external": 0.1}, limit=10
    )
    evalHeavy = allocateSourceCandidates(
        candidates, {"rsi": 0.1, "eval": 0.8, "external": 0.1}, limit=10
    )
    assert rsiHeavy["quota"]["rsi"] > evalHeavy["quota"]["rsi"]
    assert evalHeavy["quota"]["eval"] > rsiHeavy["quota"]["eval"]
    assert rsiHeavy["order"][0].source == "rsi"
    assert evalHeavy["order"][0].source == "eval"


def testEmptyArmWeightRenormalizedOverPresentSources():
    """某臂无候选 → 其份额在现存源上归一，不把容量浪费给空臂。"""
    candidates = _candidates("eval", 10) + _candidates("external", 10)
    result = allocateSourceCandidates(
        candidates,
        {"rsi": 0.5, "eval": 0.3, "external": 0.2},
        limit=10,
    )
    assert result["weights"] == pytest.approx({"eval": 0.6, "external": 0.4})
    assert result["quota"] == {"eval": 6, "external": 4}


def testZeroWeightArmNotStarvedWhenCapacityAllows():
    """容量足够时零权重臂的候选仍全部出街——权重只决定优先级。"""
    candidates = _candidates("rsi", 1) + _candidates("eval", 2)
    result = allocateSourceCandidates(
        candidates,
        {"rsi": 1.0, "eval": 0.0, "external": 0.0},
        limit=10,
    )
    assert len(result["order"]) == 3
    assert result["quota"] == {"rsi": 1, "eval": 2}


def testAllZeroWeightsFallBackToEqualShare():
    """现存源权重全为 0（如只配了缺席臂）→ 均分，不把候选全丢。"""
    weights = normalizeSourceWeights(
        {"rsi": 0.0, "eval": 0.0, "external": 0.0}, ["eval", "external"]
    )
    assert weights == pytest.approx({"eval": 0.5, "external": 0.5})


def testCollectorPullsAllThreeArmsAndAppliesPolicyWeights(monkeypatch):
    """收集器从三臂真实取数，最新策略版本驱动加权顺序；只选择不应用。"""
    from neurova.evolution.rsi import policy_runtime
    from neurova.evolution.rsi.generation_ledger import GenerationLedger
    from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
    from neurova.evolution.rsi.self_improvement_proposer import ProposalType
    from neurova.evolution.rsi.target_registry import EvolutionTargetRegistry

    class _Proposal:
        def __init__(self, proposalId: str, proposalType: ProposalType):
            self.proposal_id = proposalId
            self.proposal_type = proposalType
            self.target = "skills/demo.md"
            self.risk_level = "low"
            self.created_at = ""

    class _Proposer:
        def list_pending_proposals(self):
            return [
                _Proposal("pr-1", ProposalType.PR_PATCH),
                _Proposal("skill-1", ProposalType.SKILL_MANIFEST),
            ]

    class _Rsi:
        agent_id = "agentWeighted"

        def __init__(self):
            self.self_improvement_proposer = _Proposer()

        def pendingManualOptimizations(self):
            return [
                {
                    "optimization_id": "opt-r1-1",
                    "system": "tool_memory",
                    "parameter": "tool_memory.success_bonus",
                    "application_state": "pending",
                }
            ]

    monkeypatch.setattr(
        policy_runtime,
        "activeSourceWeights",
        lambda: {"rsi": 0.7, "eval": 0.2, "external": 0.1},
    )
    from neurova.evolution.eval.service import SkillEvolutionService

    monkeypatch.setattr(
        SkillEvolutionService,
        "list_proposals",
        lambda self, status=None: [
            {
                "proposal_id": "eval-1",
                "skill_id": "demo",
                "artifact_type": "skillText",
                "status": "pending",
            }
        ],
    )

    orch = GenerationOrchestrator(
        rsiOrchestrator=_Rsi(),
        ledger=GenerationLedger(),
        registry=EvolutionTargetRegistry(),
    )
    result = orch.weightedPendingCandidates(limit=50)

    assert result["configuredWeights"] == {"rsi": 0.7, "eval": 0.2, "external": 0.1}
    assert result["weights"] == pytest.approx({"rsi": 0.7, "eval": 0.2, "external": 0.1})
    assert result["order"][0].source == "rsi"
    ids = {candidate.candidateId for candidate in result["order"]}
    assert ids == {"opt-r1-1", "eval-1", "skill-1", "pr-1"}
    byId = {candidate.candidateId: candidate for candidate in result["order"]}
    assert byId["eval-1"].source == "eval"
    assert byId["skill-1"].source == "eval"
    assert byId["pr-1"].source == "external"
    assert byId["pr-1"].kind == "patch"
    # 只选择不应用：读面不携带任何"已应用/可自动应用"的语义
    assert "applied" not in result
    assert not hasattr(orch, "applyWeightedCandidates")


def testStatusReadoutExposesWeightedPlan(monkeypatch):
    """sourceWeights 调度进既有状态面：/rsi/status 的读数不再只有单臂计数。"""
    from unittest.mock import MagicMock

    from neurova.evolution.eval.service import SkillEvolutionService
    from neurova.evolution.rsi import policy_runtime
    from neurova.evolution.rsi.generation_ledger import GenerationLedger
    from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
    from neurova.evolution.rsi.orchestrator import RSIOrchestrator
    from neurova.evolution.rsi.target_registry import EvolutionTargetRegistry

    monkeypatch.setattr(
        policy_runtime,
        "activeSourceWeights",
        lambda: {"rsi": 0.6, "eval": 0.3, "external": 0.1},
    )
    monkeypatch.setattr(
        SkillEvolutionService, "list_proposals", lambda self, status=None: []
    )

    def _rsi():
        return RSIOrchestrator(
            sleep_system=MagicMock(),
            emotion_system=MagicMock(),
            experience_system=MagicMock(),
            tool_memory_system=MagicMock(),
        )

    rsi = _rsi()
    monkeypatch.setattr(
        rsi,
        "pendingManualOptimizations",
        lambda: [{"optimization_id": "opt-r1-1", "system": "tool_memory"}],
    )
    rsi.generationOrchestrator = GenerationOrchestrator(
        rsiOrchestrator=rsi,
        ledger=GenerationLedger(),
        registry=EvolutionTargetRegistry(),
    )
    readout = rsi.get_status()["weighted_candidates"]
    assert readout["total_available"] == 1
    assert readout["configured_weights"] == {"rsi": 0.6, "eval": 0.3, "external": 0.1}
    assert readout["weights"] == pytest.approx({"rsi": 1.0})
    assert readout["top"][0]["candidate_id"] == "opt-r1-1"

    bare = _rsi()
    assert bare.get_status()["weighted_candidates"] is None
