# -*- coding: utf-8 -*-
"""A13-02：create_knowledge 去重 / 同源覆盖按属主隔离，重复回执收敛。

根因（改前实证）：指纹去重与 TB 同源覆盖两条扫描只比较 tenant，不比较
owner_user_id；同 agent 同租户下，用户 B 与 A 同正文会命中 A 的条目并把来源
追加到 A 条目后回 A 的 id/owner；B 用更晚的源时间重导同 source_path 更会直接
覆盖 A 的私有条目正文/title/chunks。两条扫描都必须按属主隔离，跨属主同内容
按新条目处理；同内容重复回执只回 {duplicate: true, knowledge_id}，不冒用完整
条目内容。
"""

from __future__ import annotations

import pytest

from neurova.knowledge.repository import KnowledgeRepository

TENANT = "t1"


@pytest.fixture
def repo(tmp_path):
    return KnowledgeRepository(str(tmp_path / "kb"))


class TestCrossOwnerBoundary:
    def testSameContentDifferentOwnerCreatesOwnEntry(self, repo):
        first = repo.create_knowledge(
            agent_id="agent", title="A 私有", content="同一份正文",
            source="upload:a", owner_user_id="u1", tenant_id=TENANT, dedupe=True)
        second = repo.create_knowledge(
            agent_id="agent", title="B 私有", content="同一份正文",
            source="upload:b", owner_user_id="u2", tenant_id=TENANT, dedupe=True)

        assert second["knowledge_id"] != first["knowledge_id"], (
            "跨属主同内容命中了他人条目——B 的创建被静默丢弃并回他人 id"
        )
        assert second.get("duplicate") is not True
        assert second["owner_user_id"] == "u2"
        assert second["title"] == "B 私有"

        storedA = repo.find_item(first["knowledge_id"])[1]
        assert storedA["owner_user_id"] == "u1"
        assert storedA["title"] == "A 私有"
        assert [s.get("source") for s in storedA.get("sources") or []] == ["upload:a"], (
            "B 的来源被追加进 A 的条目"
        )

    def testSameSourcePathDifferentOwnerDoesNotOverwrite(self, repo):
        first = repo.create_knowledge(
            agent_id="agent", title="A 课件", content="A 旧正文",
            source="import:课件.pdf", source_type="pdf",
            source_path="docs/课件.pdf", owner_user_id="u1", tenant_id=TENANT,
            source_modified_at="2024-03-01T08:00:00+00:00", dedupe=True)
        second = repo.create_knowledge(
            agent_id="agent", title="B 课件", content="B 新版正文",
            source="import:课件.pdf", source_type="pdf",
            source_path="docs/课件.pdf", owner_user_id="u2", tenant_id=TENANT,
            source_modified_at="2026-01-02T10:00:00+00:00", dedupe=True)

        assert second["knowledge_id"] != first["knowledge_id"], (
            "跨属主同源路径命中他人条目——新内容会覆盖他人私有正文"
        )
        assert second.get("source_updated") is not True
        assert second["owner_user_id"] == "u2"

        storedA = repo.find_item(first["knowledge_id"])[1]
        assert storedA["title"] == "A 课件"
        assert storedA["content"] == "A 旧正文"
        assert not storedA.get("revisions"), "A 的条目被记了他人覆盖的 revision"

    def testSameOwnerDedupeReturnsMinimalReceipt(self, repo):
        first = repo.create_knowledge(
            agent_id="agent", title="预算", content="正文",
            source="upload:a", owner_user_id="u1", tenant_id=TENANT, dedupe=True)
        second = repo.create_knowledge(
            agent_id="agent", title="预算副本", content="正文",
            source="upload:b", owner_user_id="u1", tenant_id=TENANT, dedupe=True)

        assert second == {"knowledge_id": first["knowledge_id"], "duplicate": True}
        stored = repo.find_item(first["knowledge_id"])[1]
        assert [s.get("source") for s in stored.get("sources") or []] == ["upload:a", "upload:b"]

    def testSameOwnerSourceUpdateStillWorks(self, repo):
        first = repo.create_knowledge(
            agent_id="agent", title="课件", content="旧正文",
            source="import:课件.pdf", source_type="pdf",
            source_path="docs/课件.pdf", owner_user_id="u1", tenant_id=TENANT,
            source_modified_at="2024-03-01T08:00:00+00:00", dedupe=True)
        second = repo.create_knowledge(
            agent_id="agent", title="课件", content="新正文",
            source="import:课件.pdf", source_type="pdf",
            source_path="docs/课件.pdf", owner_user_id="u1", tenant_id=TENANT,
            source_modified_at="2026-01-02T10:00:00+00:00", dedupe=True)

        assert second["source_updated"] is True
        assert second["knowledge_id"] == first["knowledge_id"]
        assert second["content"] == "新正文"

    def testEmptyOwnerNormalizesToDefault(self, repo):
        first = repo.create_knowledge(
            agent_id="agent", title="t", content="同文", tenant_id=TENANT, dedupe=True)
        second = repo.create_knowledge(
            agent_id="agent", title="t2", content="同文",
            owner_user_id="default", tenant_id=TENANT, dedupe=True)

        assert second.get("duplicate") is True
        assert second["knowledge_id"] == first["knowledge_id"]

    def testApiDuplicateReceiptIsMinimal(self, repo, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api import auth as knowledge_auth
        from neurova.api.endpoints import knowledge as knowledge_module
        from neurova.api.endpoints import knowledge_core

        monkeypatch.setattr(knowledge_core, "get_repository", lambda: repo)
        app = FastAPI()
        app.include_router(knowledge_module.router, prefix="/api/v1/knowledge")
        user = {"user_id": "u1", "username": "a", "role": "user", "tenant_id": TENANT}
        app.dependency_overrides[
            knowledge_auth.get_current_user_or_service] = lambda: user
        client = TestClient(app)
        payload = {"title": "t", "content": "api 重复正文"}
        first = client.post("/api/v1/knowledge", json=payload)
        assert first.status_code == 200, first.text
        second = client.post("/api/v1/knowledge", json=payload)
        assert second.status_code == 200, second.text
        body = second.json()
        assert body == {
            "knowledge_id": first.json()["knowledge_id"],
            "duplicate": True,
        }, f"重复回执泄露了完整条目字段：{sorted(body)}"
