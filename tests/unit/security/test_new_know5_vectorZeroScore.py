# -*- coding: utf-8 -*-
"""NEW-KNOW-5：0 分向量候选不得进入召回/RRF（仅有正相似度才算命中）。"""
from __future__ import annotations

from neurova.cognitive_layers.memory_layer.unified_vector_store import UnifiedVectorStore


def testZeroSimilarityVectorCandidatesAreDropped():
    store = UnifiedVectorStore(backend="tfidf")
    store.index_memories([{"id": "m1", "content": "alpha 主题"}])
    hits = store.search("完全无关的查询", limit=5)
    assert hits == [], f"0 分向量候选不应返回: {hits}"
