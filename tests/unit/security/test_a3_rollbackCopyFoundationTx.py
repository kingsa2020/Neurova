# -*- coding: utf-8 -*-
"""A3 残余：rollback_revision / 共享与跨租户副本写入统一事务与治理投影。"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.repository import KnowledgeRepository

SRC_ADMIN = {"user_id": "1", "username": "src-admin", "role": "admin", "tenant_id": "tenant-a"}
DST_ADMIN = {"user_id": "3", "username": "dst-admin", "role": "admin", "tenant_id": "tenant-b"}
ADMIN = {"user_id": "u1", "role": "admin"}


def _activeFactContents(repo):
    store = KnowledgeFactStore(repo._narrative_db_path)
    try:
        rows = store.queryReadOnly(
            "SELECT object_term FROM knowledge_facts WHERE status = 'active'"
        )
        return [str(r["object_term"] or "") for r in rows]
    finally:
        store.close()


class TestRollbackGovernanceAndIndex:
    def testRollbackRestoresGovernanceAndIndex(self, tmp_path):
        repo = KnowledgeRepository(tmp_path)
        item = repo.create_knowledge(
            "default", title="回滚条目", content="第一版 rollbackalphaonly", owner_user_id="u1"
        )
        kid = item["knowledge_id"]
        assert any("rollbackalphaonly" in c for c in _activeFactContents(repo))

        assert repo.update_knowledge("default", kid, {"content": "第二版 rollbackbetaonly"})
        assert any("rollbackbetaonly" in c for c in _activeFactContents(repo))

        rolled = repo.rollback_revision(kid, 0)
        assert rolled is not None and rolled["content"] == "第一版 rollbackalphaonly"
        contents = _activeFactContents(repo)
        # A→B→A 的"退回旧文本是否新开一代"属 019b 既有裁定（项目前钉为漂移告警，
        # 另票处理）；本修复保证回滚不再把新版本治理行留在 active。
        assert not any("rollbackbetaonly" in c for c in contents), (
            "回滚后新版本治理行未收回: %r" % contents
        )

        hits = repo.search_visible_items(ADMIN, "rollbackalphaonly", scope="all", limit=5)
        assert any(h["knowledge_id"] == kid for h in hits), "回滚后索引未按回滚文本重建"
        stale = repo.search_visible_items(ADMIN, "rollbackbetaonly", scope="all", limit=5)
        assert not any(h["knowledge_id"] == kid for h in stale), "回滚后索引仍保留新文本"

    def testRollbackGovernanceFailureRollsBackItem(self, tmp_path, monkeypatch):
        repo = KnowledgeRepository(tmp_path)
        item = repo.create_knowledge(
            "default", title="回滚失败", content="第一版", owner_user_id="u1"
        )
        kid = item["knowledge_id"]
        repo.update_knowledge("default", kid, {"content": "第二版"})

        def boom():
            raise RuntimeError("governance down")

        monkeypatch.setattr(repo, "_syncEntryGovernance", boom)
        with pytest.raises(RuntimeError, match="governance down"):
            repo.rollback_revision(kid, 0)

        stored = repo.get_item("default", kid)
        assert stored["content"] == "第二版", "治理投影失败必须整体回滚条目内容"
        assert not any("第一版" in c for c in _activeFactContents(repo))


class TestPublishCopyGovernanceTransaction:
    def testPublishCopyGovernanceFailureRollsBackCopyAndRequest(self, tmp_path, monkeypatch):
        repo = KnowledgeRepository(tmp_path)
        entry = repo.create_knowledge(
            "agent-1", title="跨租户条目", content="跨租户正文",
            tenant_id="tenant-a", owner_user_id="2",
        )
        kid = entry["knowledge_id"]
        req = repo.request_publish_copy(SRC_ADMIN, kid, "tenant-b")

        def boom():
            raise RuntimeError("governance down")

        monkeypatch.setattr(repo, "_syncEntryGovernance", boom)
        with pytest.raises(RuntimeError, match="governance down"):
            repo.decide_publish_copy(DST_ADMIN, req["request_id"], approve=True)

        src = repo.get_item("agent-1", kid)
        requests = src.get("copy_requests") or []
        assert all(r.get("status") != "approved" for r in requests), (
            "治理失败不得留下已批准状态: %r" % requests
        )
        copies = [
            it for items in repo._items.values() for it in items
            if it.get("origin_knowledge_id") == kid
        ]
        assert copies == [], "治理失败不得留下幽灵副本: %r" % copies

    def testSharedEntryGovernanceFailureRollsBack(self, tmp_path, monkeypatch):
        repo = KnowledgeRepository(tmp_path)
        entry = repo.create_knowledge(
            "agent-1", title="共享条目", content="共享正文",
            tenant_id="tenant-a", owner_user_id="2",
        )
        kid = entry["knowledge_id"]

        def boom():
            raise RuntimeError("governance down")

        monkeypatch.setattr(repo, "_syncEntryGovernance", boom)
        with pytest.raises(RuntimeError, match="governance down"):
            repo.share_tenants(SRC_ADMIN, kid, ["tenant-b"])

        stored = repo.get_item("agent-1", kid)
        assert stored.get("shared_with") == [], (
            "共享写入治理失败必须回滚，不得留下半截 shared_with: %r"
            % stored.get("shared_with")
        )
