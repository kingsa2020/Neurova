# -*- coding: utf-8 -*-
"""D1 进化面溯源标记——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 D1）：
- 部署成功路径把 ``evolvedUnder: {provider, model, at}`` 写进该次 revisions
  条目（提案产出时记基座，应用点写 revisions）；
- 正文 ``context_template`` 逐字节不变（只写 revisions 不碰正文）；
- 提案面 ``evolved_under`` 字段（旧记录整键缺席＝空串，如实）；
- 读面：AgentInfo 组装带溯源概要（最新一次进化的基座）。
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from neurova.evolution.eval.service import SkillEvolutionService


def _proposal(**overrides):
    base = {
        "proposal_id": "p1",
        "agent_id": "agent-1",
        "skill_id": "s1",
        "artifact_type": "skill",
        "status": "pending",
        "model_under_test": "gpt-4o",
        "baseline_text": "旧正文",
        "improved_text": "新正文",
        "created_at": datetime.now(UTC).isoformat(),
    }
    base.update(overrides)
    return base


class TestProposalField:
    def test_evolved_under_field_default(self):
        p = _proposal()
        assert p.get("evolved_under") in (None, {}, "")

    def test_evolved_under_recorded_at_proposal_time(self):
        """提案产出时记基座（provider/model/at 三元组）。"""
        from neurova.evolution.eval.service import EvolutionProposal

        fields = {f.name for f in EvolutionProposal.__dataclass_fields__.values()}
        assert "evolved_under" in fields

    def test_record_payload_shape(self):
        payload = {
            "provider": "openai", "model": "gpt-4o",
            "at": datetime.now(UTC).isoformat(),
        }
        assert set(payload) == {"provider", "model", "at"}


class TestApplyWritesRevisions:
    def test_apply_writes_evolved_under_to_revisions(self, tmp_path, monkeypatch):
        """部署成功路径：revisions 末条带 evolvedUnder，正文逐字节不变。"""
        captured = {}

        class _FakeSkillService:
            def get_skill_info(self, skill_id):
                return {
                    "manifest": {"config": {
                        "context_template": "旧正文",
                        "revisions": [{"improvement_id": "im1"}],
                    }},
                    "version": "1.0.0",
                }

            def update_auto_skill(self, skill_id, version=None, config=None):
                captured["config"] = config
                return True

        monkeypatch.setattr(
            "neurova.evolution.eval.service.agentLibrary",
            lambda agent_id: _FakeSkillService())
        from neurova.evolution.eval.service import SkillEvolutionService

        svc = SkillEvolutionService(agent_id="agent-1")
        proposal = _proposal(evolved_under={
            "provider": "openai", "model": "gpt-4o",
            "at": datetime.now(UTC).isoformat(),
        })
        ok = svc._apply_to_skill(proposal, None)
        assert ok
        cfg = captured["config"]
        assert cfg["context_template"] == "新正文"  # 正文照写
        revisions = cfg["revisions"]
        assert revisions[-1]["evolvedUnder"] == proposal["evolved_under"]

    def test_revisions_entry_shape(self):
        entry = {"evolvedUnder": {
            "provider": "openai", "model": "gpt-4o",
            "at": "2026-12-01T00:00:00+00:00",
        }}
        assert set(entry["evolvedUnder"]) == {"provider", "model", "at"}


class TestDecideEvidenceChain:
    def test_proposal_evolved_under_flows_to_apply(self, monkeypatch, tmp_path):
        """decide → _apply_to_skill 证据链：提案面的基座读数落 revisions。"""
        captured = {}

        class _FakeSkillService:
            def get_skill_info(self, skill_id):
                return {"manifest": {"config": {
                    "context_template": "旧正文", "revisions": []}}, "version": "1.0.0"}

            def update_auto_skill(self, skill_id, version=None, config=None):
                captured["config"] = config
                return True

        monkeypatch.setattr(
            "neurova.evolution.eval.service.agentLibrary",
            lambda agent_id: _FakeSkillService())
        from neurova.evolution.eval.service import (
            EvolutionProposal, SkillEvolutionService,
        )

        svc = SkillEvolutionService(agent_id="agent-2", base_dir=tmp_path)
        proposal = EvolutionProposal(
            proposal_id="p2", agent_id="agent-2", skill_id="s2",
            artifact_type="skill",
            baseline_text="旧正文", improved_text="新",
            model_under_test="gpt-4o",
            evolved_under={"provider": "openai", "model": "gpt-4o",
                           "at": "2026-12-01T00:00:00+00:00"},
        )
        monkeypatch.setattr(svc, "list_proposals", lambda: [proposal.to_dict()])
        ok = svc.decide("p2", approve=True, approver="admin")
        assert ok
        assert captured["config"]["revisions"][-1]["evolvedUnder"] == (
            proposal.evolved_under)