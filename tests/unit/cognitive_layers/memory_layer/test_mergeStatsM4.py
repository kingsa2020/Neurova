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


def testHighVarianceMergeEntersReviewQueueWithoutAutoArchive():
    # archive_threshold 抬到 30：产物均温 20 本会落归档分支，复核未决时不得自动归档。
    engine = SleepConsolidation(memory_manager=None, archive_threshold=30.0)

    merged, _ = engine.consolidate(
        [
            _record("a", SHORT, 0.0),
            _record("b", LONG, 40.0),
        ]
    )

    product = next(memory for memory in merged if memory.merged_from)
    queue = engine.getMergeReviewQueue()
    assert len(queue) == 1
    entry = queue[0]
    assert entry["merge_id"] == product.id
    assert entry["status"] == "pending"
    assert entry["source_memories"] == ["a", "b"]
    assert entry["merge_stats"]["temperatureVar"] == 400.0
    assert product.metadata["_merge_review"] is True
    assert product.is_archived is False


def testPendingReviewProductIsHeldOutOfNextConsolidation():
    engine = SleepConsolidation(memory_manager=None, archive_threshold=30.0)
    merged, _ = engine.consolidate(
        [
            _record("a", SHORT, 0.0),
            _record("b", LONG, 40.0),
        ]
    )
    product = next(memory for memory in merged if memory.merged_from)

    mergedSecond, resultsSecond = engine.consolidate(
        [product, _record("c", LONG + "，重试三次后仍未恢复", 60.0)]
    )

    assert any(memory.id == product.id for memory in mergedSecond)
    assert all(len(result.source_ids) < 2 for result in resultsSecond)
    assert len(engine.getMergeReviewQueue(status="pending")) == 1


def testResolvedReviewEntryLetsProductFollowArchiveThreshold():
    engine = SleepConsolidation(memory_manager=None, archive_threshold=30.0)
    engine.consolidate(
        [
            _record("a", SHORT, 0.0),
            _record("b", LONG, 40.0),
        ]
    )
    entry = engine.getMergeReviewQueue()[0]

    updated = engine.resolveMergeReview(entry["review_id"], "accepted")

    assert updated["status"] == "resolved"
    assert engine.getMergeReviewQueue(status="pending") == []
    product = MemoryRecord(
        id=entry["merge_id"],
        content=LONG,
        temperature=20.0,
        metadata={"_merge_review": True},
    )
    assert engine.apply_sleep_decay([product])[0].is_archived is True


def testMergeReviewQueuePersistsInSleepLogFile(tmp_path):
    path = tmp_path / "sleep_logs.json"
    engine = SleepConsolidation(
        memory_manager=None, logs_store_path=str(path), archive_threshold=30.0
    )
    engine.consolidate(
        [
            _record("a", SHORT, 0.0),
            _record("b", LONG, 40.0),
        ]
    )
    engine.persist_logs()

    reloaded = SleepConsolidation(
        memory_manager=None, logs_store_path=str(path), archive_threshold=30.0
    )
    queue = reloaded.getMergeReviewQueue()

    assert len(queue) == 1
    assert queue[0]["merge_id"] == engine.getMergeReviewQueue()[0]["merge_id"]


def testMergeReviewQueueOrdersByTemperatureVariance():
    # 复核队列的排序面消费方差：不确定度高的先看，而不是按入队先后。
    engine = SleepConsolidation(memory_manager=None, archive_threshold=30.0)
    engine.consolidate(
        [
            _record("a", SHORT, 0.0),
            _record("b", LONG, 40.0),
        ]
    )
    engine.consolidate(
        [
            _record("c", "归档任务失败后重跑", 0.0),
            _record("d", "归档任务失败后重跑并补齐索引", 100.0),
        ]
    )

    queue = engine.getMergeReviewQueue()

    assert [entry["merge_stats"]["temperatureVar"] for entry in queue] == [
        2500.0, 400.0,
    ]

