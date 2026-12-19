# -*- coding: utf-8 -*-
"""NEW-KNOW-1 / A3：update_chunk 同批同步治理事务，FTS 按分块编辑后的文本建索引。"""
from __future__ import annotations

import pytest

from neurova.knowledge.repository import KnowledgeRepository
from neurova.knowledge.splitter import split_with_meta

ADMIN = {"user_id": "1", "role": "admin"}


def _makeRepo(tmp_path):
    r = KnowledgeRepository(str(tmp_path / "kb"))
    text = "第一块旧内容 关键词甲。" * 60 + "\n\n" + "第二块旧内容 关键词乙。" * 60
    item = r.create_knowledge(
        "default", "双块条目", text, owner_user_id="1", chunks=split_with_meta(text)
    )
    return r, item["knowledge_id"]


def testUpdateChunkFtsMatchesEditedChunkText(tmp_path):
    r, kid = _makeRepo(tmp_path)
    r.update_chunk(kid, 1, "第三块改写 uniquechunkterm。", user=ADMIN)
    hits = r.ftsSearch("uniquechunkterm", ADMIN, scope="all", limit=5)
    assert hits and hits[0]["id"] == kid, f"FTS 未按分块编辑后的内容更新: {hits}"


def testUpdateChunkSyncsGovernanceAndRollsBackOnFailure(tmp_path, monkeypatch):
    r, kid = _makeRepo(tmp_path)
    old = r.get_item("default", kid)["chunks"][1]["content"]

    def boom():
        raise RuntimeError("governance down")

    monkeypatch.setattr(r, "_syncEntryGovernance", boom)
    with pytest.raises(RuntimeError, match="governance down"):
        r.update_chunk(kid, 1, "不应落盘。", user=ADMIN)
    assert r.get_item("default", kid)["chunks"][1]["content"] == old
