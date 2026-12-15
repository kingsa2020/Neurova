# -*- coding: utf-8 -*-
"""U5 M5：每源校准权重接入 M1 融合层。

红灯判据：融合调用点不读校准权重（无 `recall_fusion.weights` 读数，偏差源排序不变）。
绿灯判据：无 measured 样本时全部 1.0 且与旧版排序一致；有 measured 偏差时权重真进
融合；unevidenced 不参与降权；关闭开关即回滚。
"""
from __future__ import annotations

import pytest

from neurova.agent.memory_retrieval_chain import (
    MemoryRetrievalChain,
    RetrievalContext,
    RetrievalResult,
    RetrievalStrategy,
    qualityFromScore,
    resetSourceCalibrationWeightCache,
    sourceCalibrationWeights,
)
from neurova.agent.recall_coordinate import fuseRecallSources


class _FactStoreStub:
    def __init__(self, facts):
        self._facts = [dict(fact) for fact in facts]

    def searchableFacts(self, agentId=None, tenantId="default"):
        return [dict(fact) for fact in self._facts]


class _FakeRetriever:
    def __init__(self, name, priority, memories, quality=0.9):
        self.name = name
        self.priority = priority
        self._memories = memories
        self._quality = quality

    async def retrieve(self, context):
        return RetrievalResult(
            memories=[dict(row) for row in self._memories],
            source=self.name,
            quality=self._quality,
            quality_level=qualityFromScore(self._quality),
            retrieval_time=0.0,
        )

    def get_quality_score(self, results, query):
        return self._quality


def _facts(source: str, label: str, count: int) -> list[dict]:
    return [
        {
            "adoption_outcome": label,
            "confidence": 0.8 if label == "success" else 0.2,
            "qualifier": {"_source_profile": {"sourceType": source}},
        }
        for _ in range(count)
    ]


def _patchStore(monkeypatch, facts):
    import neurova.knowledge.foundation.knowledge_facts as factsModule

    monkeypatch.setattr(
        factsModule, "get_knowledge_fact_store", lambda: _FactStoreStub(facts)
    )


def _retrievers():
    return [
        _FakeRetriever(
            "GraphRetriever", 10, [{"memory_id": "g-erp", "source": "erp", "score": 0.9}]
        ),
        _FakeRetriever(
            "KnowledgeRetriever",
            25,
            [{"memory_id": "k-crm", "source": "crm", "score": 0.9}],
        ),
    ]


def _context(agentId: str) -> RetrievalContext:
    return RetrievalContext(
        query="q",
        limit=5,
        strategy=RetrievalStrategy.CHAIN,
        metadata={"agent_id": agentId, "tenant_id": "default"},
    )


async def _run(chain, context):
    return await chain.retrieve(context)


def _build(retrievers):
    chain = MemoryRetrievalChain()
    for retriever in retrievers:
        chain.add_retriever(retriever)
    return chain


@pytest.fixture(autouse=True)
def _isolateSourceWeights(monkeypatch):
    resetSourceCalibrationWeightCache()
    monkeypatch.delenv("NEUROVA_RECALL_SOURCE_WEIGHTS", raising=False)
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    yield
    resetSourceCalibrationWeightCache()


@pytest.mark.asyncio
async def testNoMeasuredSamplesKeepsLegacyFusion(monkeypatch):
    _patchStore(monkeypatch, _facts("crm", "unevidenced", 20) + _facts("erp", "unevidenced", 20))
    context = _context("u5-none")

    retrievers = _retrievers()
    direct = [
        await retriever.retrieve(context) for retriever in retrievers
    ]
    baseline = fuseRecallSources(direct, limit=5)

    fused = await _run(_build(retrievers), context)

    assert fused.metadata["recall_fusion"]["weights"] == {
        "GraphRetriever": 1.0,
        "KnowledgeRetriever": 1.0,
    }
    assert [row["memory_id"] for row in fused.memories] == [
        row["memory_id"] for row in baseline["shadow"]
    ]


@pytest.mark.asyncio
async def testMeasuredBiasRoutesThroughM1Fusion(monkeypatch):
    _patchStore(
        monkeypatch,
        _facts("crm", "success", 20) + _facts("erp", "failure", 20),
    )
    context = _context("u5-bias")

    fused = await _run(_build(_retrievers()), context)
    weights = fused.metadata["recall_fusion"]["weights"]

    assert weights["KnowledgeRetriever"] == 2.0
    assert weights["GraphRetriever"] == 0.25
    assert [row["memory_id"] for row in fused.memories] == ["k-crm", "g-erp"]


@pytest.mark.asyncio
async def testUnevidencedRouteStaysAtUnitWeight(monkeypatch):
    _patchStore(
        monkeypatch,
        _facts("crm", "success", 20) + _facts("erp", "unevidenced", 50),
    )
    context = _context("u5-blind")

    fused = await _run(_build(_retrievers()), context)

    assert fused.metadata["recall_fusion"]["weights"] == {
        "GraphRetriever": 1.0,
        "KnowledgeRetriever": 1.0,
    }


def testWeightsSwitchOffRollsBackToUnitWeights(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_SOURCE_WEIGHTS", "off")
    _patchStore(
        monkeypatch,
        _facts("crm", "success", 20) + _facts("erp", "failure", 20),
    )

    assert sourceCalibrationWeights(["crm", "erp"], agentId="u5-off") == {
        "crm": 1.0,
        "erp": 1.0,
    }
