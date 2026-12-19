# -*- coding: utf-8 -*-
"""NEW-KNOW-8：混合检索先按可见集过滤再截取 take，避免不可见命中占名额。"""
from __future__ import annotations

from neurova.knowledge import hybrid


class _Repo:
    def visible_items(self, user, **kwargs):
        return [{"knowledge_id": "vis1", "title": "V", "content": "可见内容"}]

    def search_visible_items(self, **kwargs):
        return [{"knowledge_id": "vis1", "title": "V", "content": "可见内容", "score": 0.4}]


def testInvisibleGraphHitDoesNotConsumeTakeSlot(monkeypatch):
    monkeypatch.setenv("NEUROVA_KB_MAIN_RERANK", "off")
    results = hybrid.hybrid_search_knowledge(
        _Repo(), {"user_id": "u1"}, "可见",
        limit=1, vector_index=None,
        graphRanks=[("hidden", 1.0), ("vis1", 0.1)], graphWeight=1000.0,
    )
    assert [r["knowledge_id"] for r in results] == ["vis1"], results
