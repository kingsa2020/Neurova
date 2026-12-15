# -*- coding: utf-8 -*-
"""V7：语义合并策略启用时，不可重建细节的簇必须拒绝合并（默认策略不变）。"""
from __future__ import annotations

from neurova.cognitive_layers.memory_layer.sleep import (
    MemoryRecord,
    SleepConsolidation,
)

UNIT = [1.0, 0.0, 0.0, 0.0]


def _record(rid, content, temperature=50.0):
    return MemoryRecord(
        id=rid,
        content=content,
        embedding=list(UNIT),
        categories=["conversation"],
        temperature=temperature,
        importance=60.0,
    )


def testSemanticPolicyBlocksUnsafeDetailLoss(monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_MERGE_POLICY", "semantic")
    engine = SleepConsolidation(memory_manager=None, archive_threshold=30.0)

    merged, results = engine.consolidate([
        _record("a", "订单金额 10 元"),
        _record("b", "订单金额 20 元"),
    ])

    assert len(merged) == 2
    assert {memory.id for memory in merged} == {"a", "b"}
    assert results[0].blocked is True
    assert results[0].merge_stats["reconstruction_safe"] is False


def testSemanticPolicyStillMergesReconstructableDetails(monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_MERGE_POLICY", "semantic")
    engine = SleepConsolidation(memory_manager=None, archive_threshold=30.0)

    merged, results = engine.consolidate([
        _record("a", "订单已发货，重试两次"),
        _record("b", "重试两次，订单已发货"),
    ])

    product = next(memory for memory in merged if memory.merged_from)
    assert set(product.merged_from) == {"a", "b"}
    assert results[0].blocked is False
    assert results[0].merge_stats["reconstruction_safe"] is True


def testDefaultPolicyKeepsNearEquivalentAdmission(monkeypatch):
    monkeypatch.delenv("NEUROVA_MEMORY_MERGE_POLICY", raising=False)
    engine = SleepConsolidation(memory_manager=None, archive_threshold=30.0)

    merged, results = engine.consolidate([
        _record("a", "订单金额 10 元"),
        _record("b", "订单金额 20 元"),
    ])

    assert len(merged) == 2
    assert all(result.blocked is False for result in results)
    assert all(not result.source_ids for result in results) or all(
        len(result.source_ids) == 1 for result in results
    )
