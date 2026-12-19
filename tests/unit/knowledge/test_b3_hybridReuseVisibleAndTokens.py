# -*- coding: utf-8 -*-
"""B3：hybrid 一次可见集快照复用 + BM25/FTS 共享一次语料分词。"""
from __future__ import annotations

from neurova.knowledge import hybrid
from neurova.knowledge import search as search_mod
from neurova.knowledge.repository import KnowledgeRepository

ALICE = {"user_id": "1", "role": "user", "username": "alice"}


def testHybridReusesVisibleSnapshot(tmp_path, monkeypatch):
    repo = KnowledgeRepository(str(tmp_path / "kb"))
    for i in range(3):
        repo.create_knowledge(
            "default", title="doc %d" % i, content="shared alpha body %d" % i,
            visibility="public", owner_user_id="1",
        )
    monkeypatch.setenv("NEUROVA_KB_MAIN_RERANK", "off")
    monkeypatch.setenv("NEUROVA_KB_FTS_INDEX", "off")
    monkeypatch.setenv("NEUROVA_KB_AUX_SCAN_LIMIT", "1000")

    calls = {"visible": 0}
    original = repo.visible_items

    def counted(*args, **kwargs):
        calls["visible"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, "visible_items", counted)

    hits = hybrid.hybrid_search_knowledge(
        repo, ALICE, "shared alpha", limit=5, vector_index=None,
    )

    assert hits, "正常语料应命中"
    assert calls["visible"] == 1, (
        "一次 hybrid 只应构建一次可见集快照，实际调用 visible_items %d 次" % calls["visible"]
    )


def testLexicalRoutesShareCorpusTokenization(monkeypatch):
    class _Repo:
        def visible_items(self, user, **kwargs):
            return [
                {"knowledge_id": "k1", "title": "A", "content": "MARKERDOC alpha 正文"},
                {"knowledge_id": "k2", "title": "B", "content": "MARKERDOC beta 正文"},
            ]

        def search_visible_items(self, **kwargs):
            return [
                {"knowledge_id": "k1", "title": "A", "content": "MARKERDOC alpha 正文", "score": 0.5},
            ]

    monkeypatch.setenv("NEUROVA_KB_MAIN_RERANK", "off")
    monkeypatch.setenv("NEUROVA_KB_FTS_INDEX", "off")
    monkeypatch.setenv("NEUROVA_KB_AUX_SCAN_LIMIT", "1000")

    seen = []
    original = search_mod.tokenize

    def counted(text):
        seen.append(str(text))
        return original(text)

    monkeypatch.setattr(search_mod, "tokenize", counted)

    hybrid.hybrid_search_knowledge(
        _Repo(), ALICE, "queryonly", limit=5, vector_index=None,
    )

    docCalls = [text for text in seen if "MARKERDOC" in text]
    assert len(docCalls) == 2, (
        "同一 corpus 在 BM25/FTS 两路应只分词一次（2 文档），实际 %d 次" % len(docCalls)
    )
