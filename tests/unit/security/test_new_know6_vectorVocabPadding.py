# -*- coding: utf-8 -*-
"""NEW-KNOW-6：增量 TF-IDF 词表扩张后旧向量维度必须补齐，旧文档仍可召回。"""
from __future__ import annotations

from neurova.cognitive_layers.memory_layer.unified_vector_store import UnifiedVectorStore


def testIncrementalVocabGrowthKeepsOldVectorsSearchable():
    store = UnifiedVectorStore(backend="tfidf")
    store.index_memories([{"id": "old", "content": "alpha"}])
    first = store.search("alpha", limit=1)
    assert first and first[0]["id"] == "old" and first[0]["score"] > 0

    # 新增 >100 个新词，触发 TF-IDF vocabulary/dim 从 100 扩张
    big = " ".join(f"tok{chr(97 + (i // 26) % 26)}{chr(97 + i % 26)}" for i in range(150))
    store.index_memories([{"id": "new", "content": big}], incremental=True)
    dims = {len(v) for v in store.memory_vectors}
    assert len(dims) == 1, f"旧向量维度未补齐，仍存在漂移维度: {dims}"

    hits = store.search("alpha", limit=2)
    by_id = {h["id"]: h for h in hits}
    assert "old" in by_id, hits
    assert by_id["old"]["score"] > 0, "旧文档向量与新查询维度不一致导致相似度折零"
