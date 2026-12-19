# -*- coding: utf-8 -*-
"""B4：存量分块迁移不得发生在检索读路径，改由维护入口显式执行。"""
from __future__ import annotations

from neurova.knowledge.repository import KnowledgeRepository


def testSearchReadPathDoesNotMigrateOrWrite(tmp_path, monkeypatch):
    repo = KnowledgeRepository(tmp_path / "kb")
    item = repo.create_knowledge(
        "default", title="旧式条目", content="legacyonlytoken 整篇正文",
        owner_user_id="u1",
    )
    kid = item["knowledge_id"]
    assert repo.get_item("default", kid)["chunks"] is None

    saved = []
    original = repo._save

    def tracked():
        saved.append(1)
        return original()

    monkeypatch.setattr(repo, "_save", tracked)

    hits = repo.search_visible_items(
        {"user_id": "u1", "role": "admin"}, "legacyonlytoken", scope="all", limit=5
    )
    assert hits, "整篇模式条目仍应可检索"
    assert repo.get_item("default", kid)["chunks"] is None, (
        "检索读路径不得就地改写条目 chunks"
    )
    assert saved == [], "检索读路径不得触发 _save 全表落盘: %d 次" % len(saved)

    result = repo.maintainIndexes(force=False)
    assert result.get("migrated_chunks") == 1, result
    assert repo.get_item("default", kid)["chunks"] is not None, (
        "维护入口应完成一次性分块迁移"
    )

    reopened = KnowledgeRepository(tmp_path / "kb")
    assert reopened.get_item("default", kid)["chunks"] is not None, "迁移结果应已持久化"
