# -*- coding: utf-8 -*-
"""M4：合并产物的绝对强度与不确定性读数（`_merge_stats` / review 标记）。"""
from __future__ import annotations

import math

from neurova.cognitive_layers.memory_layer.sleep import (
    MemoryRecord,
    SleepConsolidation,
)

UNIT = [1.0, 0.0, 0.0, 0.0]
SHORT = "登录页验证码在弱网下加载超时"
LONG = "登录页验证码在弱网下加载超时，重试两次后恢复"


def _record(rid, content, temperature, recall_count=0, importance=60.0):
    return MemoryRecord(
        id=rid,
        content=content,
        embedding=list(UNIT),
        categories=["conversation"],
        temperature=temperature,
        importance=importance,
        recall_count=recall_count,
    )


def testMergeStatsCarryAbsoluteStrengthAndVariance():
    engine = SleepConsolidation(memory_manager=None)

    result = engine.merge_cluster(
        [
            _record("a", SHORT, 10.0, recall_count=3, importance=40.0),
            _record("b", LONG, 90.0, recall_count=7, importance=80.0),
        ]
    )

    stats = result.merge_stats
    assert stats["sourceTotal"] == 2
    assert stats["accessCountSum"] == 10
    assert stats["importanceSum"] == 120.0
    assert stats["temperatureVar"] == 1600.0
    assert result.review_candidate is True


def testLowVarianceMergeIsNotReviewCandidate():
    engine = SleepConsolidation(memory_manager=None)

    result = engine.merge_cluster(
        [
            _record("a", SHORT, 50.0),
            _record("b", LONG, 50.0),
        ]
    )

    assert result.merge_stats["temperatureVar"] == 0.0
    assert result.review_candidate is False


def testConsolidatedProductCarriesMergeStatsMetadata():
    engine = SleepConsolidation(memory_manager=None)
    merged, results = engine.consolidate(
        [
            _record("a", SHORT, 10.0, recall_count=3),
            _record("b", LONG, 90.0, recall_count=7),
        ]
    )

    product = next(memory for memory in merged if memory.merged_from)
    assert product.metadata["_merge_stats"]["sourceTotal"] == 2
    assert product.metadata["_merge_review"] is True
    assert results[-1].merge_stats["accessCountSum"] == 10


def testVarianceFormulaIsPopulationVariance():
    engine = SleepConsolidation(memory_manager=None)
    result = engine.merge_cluster(
        [
            _record("a", SHORT, 40.0),
            _record("b", LONG, 60.0),
        ]
    )

    expected = ((40 - 50) ** 2 + (60 - 50) ** 2) / 2
    assert math.isclose(result.merge_stats["temperatureVar"], expected)
