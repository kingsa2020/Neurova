"""记忆重排默认姿态：本地混合重排 + 有 provider 时自动切模型。

旧实现两个断点：
1. env 未设即 off（本仓默认不重排）；
2. 即便开了 `weight`，传给 WeightRerankRunner 的 docs 只有 index/id/content，
   通道分全缺 → 加权分恒 0，排序原样不变（假重排）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def _mem(memory_id: str, *, fusion: float, text: float):
    return SimpleNamespace(
        memory_id=memory_id,
        content=f"候选 {memory_id}",
        score=fusion,
        metadata={"channel_scores": {"text": text, "fusion": fusion}},
    )


def test_default_mode_is_local_hybrid(monkeypatch):
    monkeypatch.delenv("NEUROVA_MEMORY_RERANK", raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_RERANK_PROVIDER", raising=False)
    from neurova.cognitive_layers.memory_layer.neurova_recall import (
        buildMemoryReranker,
        memoryRerankMode,
    )

    assert memoryRerankMode() == "auto"
    reranker = buildMemoryReranker()
    assert callable(reranker)
    assert reranker.lastTrace["method"] == "local_rank"


def test_weight_rerank_consumes_channel_scores(monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK", "weight")
    from neurova.cognitive_layers.memory_layer.neurova_recall import buildMemoryReranker

    reranker = buildMemoryReranker()
    # m_plain 融合先验更高但文本通道几乎不相关；m_relevant 文本通道强相关。
    memories = [
        _mem("m_plain", fusion=1.0, text=0.05),
        _mem("m_relevant", fusion=0.2, text=0.95),
    ]
    assert reranker("用户偏好", memories) == ["m_relevant", "m_plain"]


def test_provider_env_auto_switches_to_model(monkeypatch):
    monkeypatch.delenv("NEUROVA_MEMORY_RERANK", raising=False)
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_PROVIDER", "fake-provider")
    import neurova.knowledge.rerank.rerank_factory as rerankFactory

    seen = []

    class _Runner:
        def rerank(self, query, docs):
            return [{"index": int(doc.get("index", pos)), "score": 1.0}
                    for pos, doc in enumerate(docs)]

    def _build(config, providerResolver=None):
        seen.append(dict(config))
        return _Runner(), "model", None

    monkeypatch.setattr(rerankFactory, "buildRunner", _build)
    from neurova.cognitive_layers.memory_layer.neurova_recall import buildMemoryReranker

    reranker = buildMemoryReranker()
    assert seen and seen[0]["method"] == "model"
    assert reranker.lastTrace["method"] == "model"