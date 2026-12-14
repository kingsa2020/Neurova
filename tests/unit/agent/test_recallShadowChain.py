# -*- coding: utf-8 -*-
"""S1：链级 shadow 只记录，不改返回结果（M1 A 方案）。

红灯判据：`MemoryRetrievalChain` 未接 shadow 观测面（无 `lastShadow`）或
shadow 改写返回结果时失败。绿灯判据：shadow on/off 的返回结果逐字段相等，
`lastShadow` 有 shadowTop/legacyTop；shadow 抛错时检索仍返回，错误如实记录。
"""
from __future__ import annotations

import logging

import pytest

from neurova.agent.memory_retrieval_chain import (
    MemoryRetrievalChain,
    RetrievalContext,
    RetrievalResult,
    RetrievalStrategy,
    qualityFromScore,
)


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


def _build(retrievers):
    chain = MemoryRetrievalChain()
    for retriever in retrievers:
        chain.add_retriever(retriever)
    return chain


async def _run(chain):
    return await chain.retrieve(
        RetrievalContext(query="q", limit=5, strategy=RetrievalStrategy.CHAIN)
    )


def _rows(result):
    return [(row.get("memory_id"), row.get("score")) for row in result.memories]


@pytest.mark.asyncio
async def testChainShadowDoesNotChangeMergedResult(monkeypatch):
    retrievers = [
        _FakeRetriever("Primary", 10, [{"memory_id": "a", "score": 90, "content": "A"}]),
        _FakeRetriever(
            "KnowledgeRetriever",
            25,
            [{"memory_id": "b", "score": 0.9, "content": "B"}],
            quality=0.6,
        ),
    ]

    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "off")
    legacy_chain = _build(retrievers)
    legacy = await _run(legacy_chain)

    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "shadow")
    shadow_chain = _build(retrievers)
    shadow = await _run(shadow_chain)

    assert _rows(shadow) == _rows(legacy)
    assert shadow.source == legacy.source
    assert shadow.quality == legacy.quality
    assert legacy_chain.lastShadow == {}
    assert shadow_chain.lastShadow["legacyTop"] == ["a", "b"]
    assert shadow_chain.lastShadow["shadowTop"] == ["a", "b"]
    assert shadow_chain.lastShadow["topOverlap"] == 1.0


@pytest.mark.asyncio
async def testChainFusionOnUsesRankFusion(monkeypatch, caplog):
    retrievers = [
        _FakeRetriever("Primary", 10, [{"memory_id": "z1", "score": 90, "content": "Z"}]),
        _FakeRetriever(
            "KnowledgeRetriever",
            25,
            [{"memory_id": "a1", "score": 0.9, "content": "A"}],
            quality=0.6,
        ),
    ]

    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "off")
    legacy = await _run(_build(retrievers))
    assert [row.get("memory_id") for row in legacy.memories] == ["z1", "a1"]

    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    chain = _build(retrievers)
    with caplog.at_level(logging.INFO, logger="neurova.agent.memory_retrieval_chain"):
        fused = await _run(chain)

    assert fused.source == "recall_fusion_v2"
    assert [row.get("memory_id") for row in fused.memories] == ["a1", "z1"]
    assert fused.quality == legacy.quality
    assert chain.lastShadow["fusion_mode"] == "on"
    assert chain.lastShadow["topOverlap"] == 1.0
    assert chain.lastShadow["kendallTau"] == -1.0
    assert chain.lastShadow["fusion_state"] == "ok"
    assert chain.lastShadow["fusionWindow"]["pairedCount"] == 0
    assert any(
        "[retrieval-shadow] on" in record.message for record in caplog.records
    )


@pytest.mark.asyncio
async def testChainFusionOnFallsBackWhenNoShadowRows(monkeypatch):
    retrievers = [
        _FakeRetriever("Primary", 10, [{"content": "Z"}]),
        _FakeRetriever("KnowledgeRetriever", 25, [{"content": "A"}], quality=0.6),
    ]
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    chain = _build(retrievers)

    result = await _run(chain)

    assert result.source == "Primary+KnowledgeRetriever"
    assert [row.get("content") for row in result.memories] == ["Z", "A"]
    assert chain.lastShadow["fusion_mode"] == "on"
    assert chain.lastShadow["fusion_state"] == "fallback_unevidenced"
    assert chain.lastShadow["shadowTop"] == []


@pytest.mark.asyncio
async def testChainFusionOnSingleRouteUsesLegacy(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    chain = _build(
        [_FakeRetriever("Primary", 10, [{"memory_id": "a", "score": 90, "content": "A"}])]
    )

    result = await _run(chain)

    assert result.source == "Primary"
    assert [row.get("memory_id") for row in result.memories] == ["a"]
    assert chain.lastShadow["fusion_mode"] == "on"
    assert chain.lastShadow["fusion_state"] == "legacy_single"
    assert chain.lastShadow["legacyTop"] == ["a"]


@pytest.mark.asyncio
async def testChainFusionOnCircuitBreaksAfterConsecutiveErrors(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    chain = _build(
        [
            _FakeRetriever("Primary", 10, [{"memory_id": "z1", "score": 90, "content": "Z"}]),
            _FakeRetriever(
                "KnowledgeRetriever",
                25,
                [{"memory_id": "a1", "score": 0.9, "content": "A"}],
                quality=0.6,
            ),
        ]
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("fusion boom")

    monkeypatch.setattr("neurova.agent.recall_coordinate.fuseRecallSources", _boom)

    for index in range(4):
        result = await _run(chain)
        assert result.source == "Primary+KnowledgeRetriever"
        assert [row.get("memory_id") for row in result.memories] == ["z1", "a1"]
        if index < 3:
            assert chain.lastShadow["fusion_state"] == "fallback_error"
            assert "fusion boom" in chain.lastShadow["error"]
        else:
            assert chain.lastShadow["fusion_state"] == "fallback_circuit_open"


@pytest.mark.asyncio
async def testChainFusionOnCircuitOpensByWindow(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    chain = _build(
        [
            _FakeRetriever("Primary", 10, [{"memory_id": "z1", "score": 90, "content": "Z"}]),
            _FakeRetriever(
                "KnowledgeRetriever",
                25,
                [{"memory_id": "a1", "score": 0.9, "content": "A"}],
                quality=0.6,
            ),
        ]
    )

    window = getattr(chain, "_fusionWindow")
    for _ in range(300):
        window.record(False, 1.0)

    result = await _run(chain)

    assert result.source == "Primary+KnowledgeRetriever"
    assert chain.lastShadow["fusion_state"] == "fallback_circuit_open"


@pytest.mark.asyncio
async def testChainShadowCoversEarlyReturnPath(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "shadow")
    chain = _build(
        [_FakeRetriever("Primary", 10, [{"memory_id": "a", "score": 90, "content": "A"}])]
    )

    result = await _run(chain)

    assert [row.get("memory_id") for row in result.memories] == ["a"]
    assert chain.lastShadow["shadowTop"] == ["a"]


@pytest.mark.asyncio
async def testChainShadowErrorWritesRetrievalShadowLog(monkeypatch, caplog):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "shadow")
    chain = _build(
        [_FakeRetriever("Primary", 10, [{"memory_id": "a", "score": 90, "content": "A"}])]
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("shadow boom")

    monkeypatch.setattr(
        "neurova.agent.recall_coordinate.fuseRecallSources", _boom
    )

    with caplog.at_level(logging.WARNING, logger="neurova.agent.memory_retrieval_chain"):
        await _run(chain)

    messages = [record.message for record in caplog.records]
    assert any("[retrieval-shadow]" in message for message in messages)
    assert any("shadow boom" in message for message in messages)


@pytest.mark.asyncio
async def testChainFusionOnErrorWritesRetrievalShadowLog(monkeypatch, caplog):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    chain = _build(
        [
            _FakeRetriever("Primary", 10, [{"memory_id": "z1", "score": 90, "content": "Z"}]),
            _FakeRetriever(
                "KnowledgeRetriever",
                25,
                [{"memory_id": "a1", "score": 0.9, "content": "A"}],
                quality=0.6,
            ),
        ]
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("fusion boom")

    monkeypatch.setattr("neurova.agent.recall_coordinate.fuseRecallSources", _boom)

    with caplog.at_level(logging.WARNING, logger="neurova.agent.memory_retrieval_chain"):
        await _run(chain)

    messages = [record.message for record in caplog.records]
    assert any("[retrieval-shadow]" in message for message in messages)
    assert any("fusion boom" in message for message in messages)


@pytest.mark.asyncio
async def testChainFusionOnRecordsPairedBaseline(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_BASELINE", "1")
    chain = _build(
        [
            _FakeRetriever("Primary", 10, [{"memory_id": "z1", "score": 90, "content": "Z"}]),
            _FakeRetriever(
                "KnowledgeRetriever",
                25,
                [{"memory_id": "a1", "score": 0.9, "content": "A"}],
                quality=0.6,
            ),
        ]
    )

    from neurova.agent import retrieval_fusion

    monkeypatch.setattr(
        retrieval_fusion,
        "fuseRetrievalResults",
        lambda results, limit=10, weights=None, k=60: (
            [{"memory_id": "a1", "score": 1.0}],
            {"routes": 1, "fused": 1},
        ),
    )

    await _run(chain)

    window = chain.lastShadow["fusionWindow"]
    assert window["pairedCount"] == 1
    assert window["pairedMinSamples"] == 100
    assert window["pairedRatioLimit"] == 2.0


@pytest.mark.asyncio
async def testChainShadowFailureDoesNotBlockRetrieval(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "shadow")
    chain = _build(
        [_FakeRetriever("Primary", 10, [{"memory_id": "a", "score": 90, "content": "A"}])]
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("shadow boom")

    monkeypatch.setattr(
        "neurova.agent.recall_coordinate.fuseRecallSources", _boom
    )

    result = await _run(chain)

    assert [row.get("memory_id") for row in result.memories] == ["a"]
    assert "shadow boom" in chain.lastShadow["error"]


def testDefaultFusionModeIsOn(monkeypatch):
    from neurova.agent.recall_coordinate import fusionMode

    monkeypatch.delenv("NEUROVA_RECALL_FUSION_V2", raising=False)
    assert fusionMode() == "on", "2026-12-14 人工拍板：M1 默认 on"

    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "off")
    assert fusionMode() == "off", "显式 off 仍可回滚"
