# -*- coding: utf-8 -*-
"""文本提案应用前的基线漂移门：registry 缺席时也必须现查当前正文。

根因：`_baselineChanged` 在 ``registry=None`` 时直接返回 False，于是
``decide(..., registry=None)`` 可以绕过漂移保护——自动应用臂（RSI 迭代）
没有进程内注册表，若不修这里，会拿旧基线产出的正文覆盖批准后被人改过的
技能正文。判据：漂移时必须落 ``baseline_changed`` 拒绝，而不是应用。
"""

from __future__ import annotations

import pytest

from neurova.evolution.eval.service import EvolutionProposal, SkillEvolutionService


class _Library:
    def __init__(self, current: str):
        self._current = current

    def get_skill_info(self, skillId: str):
        return {
            "manifest": {"config": {"context_template": self._current}},
            "version": "1.0.0",
        }


def testDecideRejectsDriftedBaselineWhenRegistryAbsent(tmp_path, monkeypatch):
    import neurova.evolution.eval.service as serviceModule

    service = SkillEvolutionService("driftAgent", base_dir=tmp_path)
    service._append_proposal(
        EvolutionProposal(
            proposal_id="evo-drift",
            agent_id="driftAgent",
            skill_id="drift_skill",
            artifact_type="skill",
            baseline_text="old body",
            improved_text="new body",
            run_id="run-1",
        )
    )
    monkeypatch.setattr(
        serviceModule, "agentLibrary", lambda agentId: _Library("changed by human")
    )

    ok = service.decide(
        "evo-drift", approve=True, registry=None, approver="auto:rsi:phase2"
    )

    assert ok is False
    row = service.list_proposals()[0]
    assert row["status"] == "rejected"
    assert row["status_reason"] == "baseline_changed"


def testDecideAppliesWhenLibraryMatchesBaseline(tmp_path, monkeypatch):
    import neurova.evolution.eval.service as serviceModule

    service = SkillEvolutionService("driftAgent", base_dir=tmp_path)
    service._append_proposal(
        EvolutionProposal(
            proposal_id="evo-ok",
            agent_id="driftAgent",
            skill_id="drift_skill",
            artifact_type="skill",
            baseline_text="old body",
            improved_text="new body",
            run_id="run-1",
        )
    )
    monkeypatch.setattr(
        serviceModule, "agentLibrary", lambda agentId: _Library("old body")
    )
    applied: list = []
    monkeypatch.setattr(
        service,
        "_apply_to_skill",
        lambda proposal, registry: applied.append(proposal["proposal_id"]) or True,
    )

    ok = service.decide(
        "evo-ok", approve=True, registry=None, approver="auto:rsi:phase2"
    )

    assert ok is True
    assert applied == ["evo-ok"]
    assert service.list_proposals()[0]["status"] == "applied"


def testRollbackProposalFallsBackToBaselineWithoutArtifact(tmp_path, monkeypatch):
    import neurova.evolution.eval.service as serviceModule

    service = SkillEvolutionService("driftAgent", base_dir=tmp_path)
    service._append_proposal(
        EvolutionProposal(
            proposal_id="evo-rb",
            agent_id="driftAgent",
            skill_id="drift_skill",
            artifact_type="skill",
            baseline_text="old body",
            improved_text="new body",
            status="applied",
        )
    )
    monkeypatch.setattr(
        serviceModule, "agentLibrary", lambda agentId: _Library("new body")
    )
    written: list = []
    monkeypatch.setattr(
        service,
        "_rollbackSkillText",
        lambda skillId, baseline: written.append((skillId, baseline)) or True,
    )

    result = service.rollbackProposal("evo-rb")

    assert result["rolled_back"] is True
    assert written == [("drift_skill", "old body")]
    assert service.list_proposals()[0]["status"] == "rolled_back"


def testRollbackProposalRefusesDriftedText(tmp_path, monkeypatch):
    import neurova.evolution.eval.service as serviceModule

    service = SkillEvolutionService("driftAgent", base_dir=tmp_path)
    service._append_proposal(
        EvolutionProposal(
            proposal_id="evo-rb2",
            agent_id="driftAgent",
            skill_id="drift_skill",
            artifact_type="skill",
            baseline_text="old body",
            improved_text="new body",
            status="applied",
        )
    )
    monkeypatch.setattr(
        serviceModule, "agentLibrary", lambda agentId: _Library("human edit")
    )
    with pytest.raises(ValueError, match="偏离提案改进形态"):
        service.rollbackProposal("evo-rb2")
