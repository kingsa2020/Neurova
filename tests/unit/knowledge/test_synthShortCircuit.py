"""M5.2 合成条目精确题面短路测试（默认关）。

契约：
- ``KnowledgeRepository.findSynthesisAnswer`` 只命中本人可见、
  ``source_type=crossdoc_synthesis`` 且归一化题面完全一致的条目；
  title 被 120 字截断时，正文 ``问题：`` 前缀同样算命中。
- 适配器 ``NEUROVA_KB_SYNTH_SHORTCIRCUIT`` 默认关：关时零调用、零行为变化；
  开时把精确命中置顶并去重截断，不改其他查询的排序；查询失败退回常规排序。
"""

import pytest

from neurova.knowledge.repository import KnowledgeRepository


QUESTION = "中国共产党第一次全国代表大会于哪一年召开？"


def _admin(userId="u1", tenantId="t1"):
    return {"user_id": userId, "role": "admin", "tenant_id": tenantId}


def _synthesisEntry(repo, question=QUESTION, title=None, tenantId="t1", owner="u1"):
    return repo.create_knowledge(
        "default",
        title=title if title is not None else question[:120],
        content="问题：" + question + "\n答案：1921年。",
        category="derived",
        tags=["crossdoc_synthesis"],
        source="crossdoc:cd_test",
        source_type="crossdoc_synthesis",
        owner_user_id=owner,
        tenant_id=tenantId,
        visibility="private",
        dedupe=True,
    )


class TestFindSynthesisAnswer:
    def test_matchesExactTitle(self, tmp_path):
        repo = KnowledgeRepository(tmp_path)
        item = _synthesisEntry(repo)
        hit = repo.findSynthesisAnswer(QUESTION, _admin())
        assert hit is not None
        assert hit["knowledge_id"] == item["knowledge_id"]

    def test_matchesTruncatedTitleViaContentPrefix(self, tmp_path):
        repo = KnowledgeRepository(tmp_path)
        longQuestion = "请根据多份文档说明" + ("党史资料中的关键时间节点" * 20) + "？"
        _synthesisEntry(repo, question=longQuestion, title=longQuestion[:120])
        hit = repo.findSynthesisAnswer(longQuestion, _admin())
        assert hit is not None
        assert hit["content"].startswith("问题：" + longQuestion)

    def test_doesNotMatchDifferentQuestion(self, tmp_path):
        repo = KnowledgeRepository(tmp_path)
        _synthesisEntry(repo)
        assert repo.findSynthesisAnswer("完全无关的问题？", _admin()) is None

    def test_ignoresNonSynthesisEntries(self, tmp_path):
        repo = KnowledgeRepository(tmp_path)
        repo.create_knowledge(
            "default", title=QUESTION, content="问题：" + QUESTION + "\n答案：普通条目。",
            owner_user_id="u1", tenant_id="t1", visibility="private",
        )
        assert repo.findSynthesisAnswer(QUESTION, _admin()) is None

    def test_scopeIsolationByTenantAndOwner(self, tmp_path):
        repo = KnowledgeRepository(tmp_path)
        _synthesisEntry(repo, tenantId="t1", owner="u1")
        assert repo.findSynthesisAnswer(QUESTION, _admin(tenantId="t2")) is None
        assert repo.findSynthesisAnswer(
            QUESTION, {"user_id": "u2", "role": "user", "tenant_id": "t1"},
        ) is None


class TestAdapterShortCircuitGate:
    @pytest.mark.asyncio
    async def test_gateOffDoesNotLookup(self, monkeypatch):
        from neurova.agent.knowledge_retriever_adapter import (
            SYNTH_SHORTCIRCUIT_ENV,
            KnowledgeRetrieverAdapter,
        )
        from neurova.agent.memory_retrieval_chain import RetrievalContext

        monkeypatch.delenv(SYNTH_SHORTCIRCUIT_ENV, raising=False)

        class _Repo:
            def findSynthesisAnswer(self, *args, **kwargs):
                raise AssertionError("门控关闭时不得查询合成条目")

        monkeypatch.setattr(
            "neurova.knowledge.hybrid.hybrid_search_knowledge",
            lambda *args, **kwargs: [],
        )
        adapter = KnowledgeRetrieverAdapter(repo=_Repo())
        result = await adapter.retrieve(
            RetrievalContext(query=QUESTION, limit=5, user_id="u1")
        )
        assert result.memories == []

    @pytest.mark.asyncio
    async def test_gateOnPrependsExactHitAndKeepsLimit(self, monkeypatch):
        from neurova.agent.knowledge_retriever_adapter import (
            SYNTH_SHORTCIRCUIT_ENV,
            KnowledgeRetrieverAdapter,
        )
        from neurova.agent.memory_retrieval_chain import RetrievalContext

        monkeypatch.setenv(SYNTH_SHORTCIRCUIT_ENV, "1")
        normal = {
            "knowledge_id": "normal-1",
            "title": "普通条目",
            "content": "与问题无关的正文。",
            "score": 0.5,
            "source": "kb",
            "source_type": "",
        }
        synth = {
            "knowledge_id": "syn-1",
            "title": QUESTION,
            "content": "问题：" + QUESTION + "\n答案：1921年。",
            "source": "crossdoc:cd_test",
            "source_type": "crossdoc_synthesis",
        }

        class _Repo:
            def findSynthesisAnswer(self, question, user, agent_id=None):
                assert question == QUESTION
                assert agent_id == "default"
                return synth

            def recordEntryInjections(self, agentId, knowledgeIds):
                return None

        monkeypatch.setattr(
            "neurova.knowledge.hybrid.hybrid_search_knowledge",
            lambda *args, **kwargs: [dict(normal)],
        )
        adapter = KnowledgeRetrieverAdapter(repo=_Repo())
        result = await adapter.retrieve(
            RetrievalContext(
                query=QUESTION, limit=1, user_id="u1",
                metadata={"agent_id": "default"},
            )
        )

        assert [m["knowledge_id"] for m in result.memories] == ["syn-1"]
        assert result.metadata["synthesis_shortcircuit"] == "syn-1"
        assert result.metadata["knowledge_entry_ids"] == ["syn-1"]

    @pytest.mark.asyncio
    async def test_gateOnLookupFailureFallsBack(self, monkeypatch):
        from neurova.agent.knowledge_retriever_adapter import (
            SYNTH_SHORTCIRCUIT_ENV,
            KnowledgeRetrieverAdapter,
        )
        from neurova.agent.memory_retrieval_chain import RetrievalContext

        monkeypatch.setenv(SYNTH_SHORTCIRCUIT_ENV, "1")
        normal = {
            "knowledge_id": "normal-1",
            "title": "普通条目",
            "content": "与问题无关的正文。",
            "score": 0.5,
            "source": "kb",
        }

        class _Repo:
            def findSynthesisAnswer(self, *args, **kwargs):
                raise RuntimeError("lookup down")

        monkeypatch.setattr(
            "neurova.knowledge.hybrid.hybrid_search_knowledge",
            lambda *args, **kwargs: [dict(normal)],
        )
        adapter = KnowledgeRetrieverAdapter(repo=_Repo())
        result = await adapter.retrieve(
            RetrievalContext(query=QUESTION, limit=5, user_id="u1")
        )

        assert [m["knowledge_id"] for m in result.memories] == ["normal-1"]
        assert "synthesis_shortcircuit" not in result.metadata
