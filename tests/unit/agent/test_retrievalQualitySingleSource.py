# -*- coding: utf-8 -*-
"""检索质量分档单一事实源（审计 2026-12-03 §5.5）。

审计称 agent 域 `_quality_from_score` 六份“完全相同”；现场核对发现是
两档画像：记忆/路由/缓存/降级四适配器用 0.9/0.7/0.5/0.3，知识/TKG
适配器用 0.9/0.7/0.4/>0（其 docstring 称“与 UnifiedRetrieverAdapter
阈值一致”与实际不符）。R7 收口为 memory_retrieval_chain 内两个具名
函数，六个适配器不再各持一份实现，行为按原画像保留。
"""

from neurova.agent.memory_retrieval_chain import (
    RetrievalQuality,
    qualityFromKnowledgeScore,
    qualityFromScore,
)


def testDefaultProfileBoundaries():
    assert qualityFromScore(0.95) is RetrievalQuality.EXCELLENT
    assert qualityFromScore(0.9) is RetrievalQuality.EXCELLENT
    assert qualityFromScore(0.75) is RetrievalQuality.GOOD
    assert qualityFromScore(0.55) is RetrievalQuality.FAIR
    assert qualityFromScore(0.35) is RetrievalQuality.POOR
    assert qualityFromScore(0.0) is RetrievalQuality.FAILED


def testKnowledgeProfileBoundaries():
    assert qualityFromKnowledgeScore(0.95) is RetrievalQuality.EXCELLENT
    assert qualityFromKnowledgeScore(0.75) is RetrievalQuality.GOOD
    assert qualityFromKnowledgeScore(0.45) is RetrievalQuality.FAIR
    assert qualityFromKnowledgeScore(0.1) is RetrievalQuality.POOR
    assert qualityFromKnowledgeScore(0.0) is RetrievalQuality.FAILED


def testAdaptersNoLongerCarryTheirOwnCopy():
    from neurova.agent import (
        knowledge_retriever_adapter,
        retriever_adapters,
        tkg_retriever_adapter,
    )

    for cls in (
        retriever_adapters.UnifiedRetrieverAdapter,
        retriever_adapters.MoERetrieverAdapter,
        retriever_adapters.CacheRetrieverAdapter,
        retriever_adapters.FallbackRetrieverAdapter,
        knowledge_retriever_adapter.KnowledgeRetrieverAdapter,
        tkg_retriever_adapter.TKGRetrieverAdapter,
    ):
        assert "_quality_from_score" not in cls.__dict__, (
            f"{cls.__name__} 仍自带一份 _quality_from_score —— 复制实现未退役"
        )
