# -*- coding: utf-8 -*-
"""A3 续：create_knowledge 去重证据与同源更新分支纳入统一事务边界。"""
from __future__ import annotations

import pytest

from neurova.knowledge.repository import KnowledgeRepository


def _boom():
    raise RuntimeError("governance down")


class TestCreateDedupeAndTBBranchFoundationTx:
    def testDuplicateEvidenceFailureRollsBackSources(self, tmp_path, monkeypatch):
        repo = KnowledgeRepository(tmp_path / "kb")
        first = repo.create_knowledge(
            "agent", "预算口径", "2026 年预算 100 万元",
            source="wecom", source_type="im", owner_user_id="u1", dedupe=True,
        )
        kid = first["knowledge_id"]

        monkeypatch.setattr(repo, "_syncEntryGovernance", _boom)
        with pytest.raises(RuntimeError, match="governance down"):
            repo.create_knowledge(
                "agent", "预算口径", "2026 年预算 100 万元",
                source="upload", source_type="pdf", owner_user_id="u1", dedupe=True,
            )

        stored = repo.get_item("agent", kid)
        assert [s.get("source") for s in stored.get("sources", [])] == ["wecom"], (
            "去重证据写入治理失败必须回滚，不得留下半截 sources: %r"
            % stored.get("sources")
        )

    def testSourceUpdateBranchFailureRollsBackEntry(self, tmp_path, monkeypatch):
        repo = KnowledgeRepository(tmp_path / "kb")
        first = repo.create_knowledge(
            "a1", title="课件", content="旧版正文",
            source="import:课件.pdf", source_type="pdf",
            source_path="docs/课件.pdf", dedupe=True,
            source_modified_at="2024-03-01T08:00:00+00:00",
        )
        kid = first["knowledge_id"]

        monkeypatch.setattr(repo, "_syncEntryGovernance", _boom)
        with pytest.raises(RuntimeError, match="governance down"):
            repo.create_knowledge(
                "a1", title="课件", content="新版正文",
                source="import:课件.pdf", source_type="pdf",
                source_path="docs/课件.pdf", dedupe=True,
                source_modified_at="2026-01-02T10:00:00+00:00",
            )

        stored = repo.get_item("a1", kid)
        assert stored["content"] == "旧版正文", (
            "同源覆盖分支治理失败必须回滚正文，不得留下半截覆盖"
        )
