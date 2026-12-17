# -*- coding: utf-8 -*-
"""A10 查询归一缓存失效接线（写入点直连，不再只靠 API 端点或 60s TTL）。

主体别名账（knowledge_subjects.aliases_json / merged_into）任何成功写路径
之后，同进程查询归一必须立即看到新别名，不必等待 TTL，也不必手工调
invalidateQueryNormalizationCache；失败写路径不得破坏写操作或缓存可用性。
"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.query_normalization import (
    invalidateQueryNormalizationCache,
    normalizeQueryForRetrieval,
)


@pytest.fixture()
def store(tmp_path):
    factStore = KnowledgeFactStore(str(tmp_path / "kb_query_norm_write.db"))
    yield factStore
    factStore.close()


@pytest.fixture(autouse=True)
def _deterministicEnv(monkeypatch):
    monkeypatch.setenv("NEUROVA_KB_QUERY_NORMALIZE", "on")
    invalidateQueryNormalizationCache()
    yield
    invalidateQueryNormalizationCache()


def test_attachAlias_invalidatesCache_immediateVisibility(store):
    """缓存已填充（无别名命中）→ attachAlias 写别名 → 立即归一命中，不等 TTL。"""
    key = store.upsertSubject("a1", "客户流失率", tenantId="t1")
    warm = normalizeQueryForRetrieval(store, "跑量怎么算", "a1", "t1")
    assert warm.appendedTerms == [], "缓存预热：写别名前不应命中"

    store.attachAlias("a1", key, "跑量", tenantId="t1", operator="tester",
                      reason="别名失效接线")

    norm = normalizeQueryForRetrieval(store, "跑量怎么算", "a1", "t1")
    assert norm.appendedTerms == ["客户流失率"], "attachAlias 后必须立即生效"
    assert norm.matchedSubjects[0].matchedVia == "alias"


def test_upsertSubjectAliasAddition_invalidatesCache(store):
    """upsertSubject 追加别名（同一主体再次登记）必须失效缓存。"""
    store.upsertSubject("a1", "客户流失率", tenantId="t1")
    warm = normalizeQueryForRetrieval(store, "跑量怎么算", "a1", "t1")
    assert warm.appendedTerms == []

    store.upsertSubject("a1", "客户流失率", aliases=["跑量"], tenantId="t1")

    norm = normalizeQueryForRetrieval(store, "跑量怎么算", "a1", "t1")
    assert norm.appendedTerms == ["客户流失率"], \
        "upsertSubject 写入新别名后必须立即生效"


def test_mergeSubjects_invalidatesCache(store):
    """mergeSubjects 改变合并链后，旧别名立即消解到幸存主体。"""
    oldKey = store.upsertSubject("a1", "老指标", aliases=["老叫法"], tenantId="t1")
    newKey = store.upsertSubject("a1", "新指标", tenantId="t1")
    warm = normalizeQueryForRetrieval(store, "老叫法是什么", "a1", "t1")
    assert warm.matchedSubjects[0].subjectKey == oldKey
    assert warm.appendedTerms == ["老指标"]

    store.mergeSubjects(oldKey, newKey, reason="测试合并失效缓存")

    norm = normalizeQueryForRetrieval(store, "老叫法是什么", "a1", "t1")
    assert norm.matchedSubjects[0].subjectKey == newKey
    assert norm.appendedTerms == ["新指标"], "合并后必须立即消解到幸存主体"


def test_failedAliasWrite_leavesStoreAndLaterInvalidationIntact(store):
    """失败写路径（空别名）不改变主体表、不破坏后续正常写与缓存失效。"""
    key = store.upsertSubject("a1", "客户流失率", tenantId="t1")
    assert normalizeQueryForRetrieval(store, "跑量", "a1", "t1").appendedTerms == []

    with pytest.raises(ValueError):
        store.attachAlias("a1", key, "   ", tenantId="t1")
    assert store.subjectFor(key)["aliases"] == [], "失败写不得改动别名账"
    assert normalizeQueryForRetrieval(store, "跑量", "a1", "t1").appendedTerms == []

    store.attachAlias("a1", key, "跑量", tenantId="t1")
    assert normalizeQueryForRetrieval(store, "跑量", "a1", "t1").appendedTerms \
        == ["客户流失率"], "失败写之后正常写仍须失效缓存"
