# -*- coding: utf-8 -*-
"""AH-12 P1：第三 historical vector collection 的构建/清理/检索与回落。

判据：
- D-26 off：不建历史集合分片，读数 `historical_count=0`，搜索为空；
- D-26 on：过期/已取代事实进历史集合，当前事实不进；关闭后分片与修订文件撤销；
- 锚点发现先走历史向量集合（`path=vector`），向量腿失败回落 SQL（`path=sql`）；
- 租户隔离：历史集合按 `(tenant, agent)` 分片，跨租户不命中。
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.ontology_vector_index import (
    COLLECTION_FACTS,
    COLLECTION_HISTORICAL,
    OntologyVectorIndex,
)
from neurova.knowledge.foundation.temporal_rewrite import resolveHistoricalAnchors
from neurova.knowledge.vector_shard_io import revisionPathFor, shardPath

AGENT = "agent_ah12_vec"
TENANT = "tenant_ah12_vec"
ENV_D26 = "NEUROVA_ONTOLOGY_TEMPORAL_REWRITE"


class BigramEngine:
    """中文字符二元组词袋桩：同一确定性编码，余弦可解释。"""

    DIM = 64

    def encode(self, text):
        vector = [0.0] * self.DIM
        chunk = "".join(str(text or "").split()).casefold()
        for i in range(len(chunk) - 1):
            index = (ord(chunk[i]) * 31 + ord(chunk[i + 1])) % self.DIM
            vector[index] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def encodeOrNone(self, text):
        return self.encode(text)


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


@pytest.fixture()
def vecDir(tmp_path):
    return tmp_path / "ontology_vec"


@pytest.fixture()
def index(vecDir):
    return OntologyVectorIndex(str(vecDir), engine=BigramEngine(), annBackend=None)


class _ExplodingVectorIndex:
    def search(self, *args, **kwargs):
        raise RuntimeError("vector leg down")


class _FixedVectorIndex:
    def __init__(self, key):
        self.key = key
        self.calls = []

    def search(self, query, tenantId, agentId, limit=5,
               collection=COLLECTION_HISTORICAL):
        self.calls.append((tenantId, agentId, collection))
        return [{"id": "f1", "title": "", "content": "", "score": 0.9,
                 "subject_key": self.key}]


def _seed(store, *, tenant=TENANT):
    key = store.upsertSubject(AGENT, "甲", tenantId=tenant)
    old = store.upsertFact(
        AGENT, key, "has_supplier", "乙公司",
        "甲 原计划 编号 SUP01 供应商 乙公司", tenantId=tenant,
        validUntil="2020-01-01T00:00:00+00:00")
    current = store.upsertFact(
        AGENT, key, "has_supplier", "丙公司",
        "甲 当前 供应商 丙公司", tenantId=tenant)
    return key, old, current


def _historicalShard(vecDir, tenant=TENANT):
    return shardPath(Path(vecDir), COLLECTION_HISTORICAL, "%s_%s" % (tenant, AGENT))


def test_collectionBuiltOnlyWhenFlagNotOff(store, index, vecDir, monkeypatch):
    key, old, current = _seed(store)
    monkeypatch.delenv(ENV_D26, raising=False)
    stats = index.ensure_indexed(store, TENANT, AGENT)
    assert stats["historical_count"] == 0
    path = _historicalShard(vecDir)
    assert not path.exists() and not revisionPathFor(path).exists(), \
        "D-26 off 必须零历史分片"
    assert index.search("原计划供应商", TENANT, AGENT,
                        collection=COLLECTION_HISTORICAL) == []

    monkeypatch.setenv(ENV_D26, "on")
    stats = index.ensure_indexed(store, TENANT, AGENT)
    assert stats["historical_count"] == 1
    assert path.exists()
    hits = index.search("原计划编号 SUP01 的供应商是谁", TENANT, AGENT,
                        collection=COLLECTION_HISTORICAL)
    ids = [hit["id"] for hit in hits]
    assert old in ids and current not in ids
    assert hits[0]["subject_key"] == key


def test_collectionClearedWhenFlagTurnsOff(store, index, vecDir, monkeypatch):
    _seed(store)
    monkeypatch.setenv(ENV_D26, "on")
    index.ensure_indexed(store, TENANT, AGENT)
    path = _historicalShard(vecDir)
    assert path.exists()

    monkeypatch.setenv(ENV_D26, "off")
    stats = index.ensure_indexed(store, TENANT, AGENT)
    assert stats["historical_count"] == 0
    assert not path.exists() and not revisionPathFor(path).exists(), \
        "翻回 off 必须撤销历史分片，不留过期索引"
    assert index.search("原计划供应商", TENANT, AGENT,
                        collection=COLLECTION_HISTORICAL) == []


def test_vectorPathPreferredOverSql(store, index, monkeypatch):
    key, _old, _current = _seed(store)
    monkeypatch.setenv(ENV_D26, "on")
    index.ensure_indexed(store, TENANT, AGENT)
    result = resolveHistoricalAnchors(
        store, "原计划编号 SUP01 的供应商是谁", tenantId=TENANT,
        agentId=AGENT, vectorIndex=index)
    assert result["path"] == "vector"
    assert key in result["anchors"]


def test_vectorLegFailureFallsBackToSql(store, monkeypatch):
    key, _old, _current = _seed(store)
    monkeypatch.setenv(ENV_D26, "on")
    result = resolveHistoricalAnchors(
        store, "原计划编号 SUP01 的供应商是谁", tenantId=TENANT,
        agentId=AGENT, vectorIndex=_ExplodingVectorIndex())
    assert result["path"] == "sql"
    assert key in result["anchors"]


def test_vectorPathTenantIsolated(store, index, monkeypatch):
    _seed(store)
    monkeypatch.setenv(ENV_D26, "on")
    index.ensure_indexed(store, TENANT, AGENT)
    result = resolveHistoricalAnchors(
        store, "原计划编号 SUP01 的供应商是谁", tenantId="tenant_other",
        agentId=AGENT, vectorIndex=index)
    assert result["anchors"] == []
    assert result["path"] == "none"


def test_vectorSearchScopedToHistoricalCollection(store, monkeypatch):
    key, _old, _current = _seed(store)
    monkeypatch.setenv(ENV_D26, "on")
    fixed = _FixedVectorIndex(key)
    result = resolveHistoricalAnchors(
        store, "原计划供应商是谁", tenantId=TENANT, agentId=AGENT,
        vectorIndex=fixed)
    assert result["anchors"] == [key]
    assert fixed.calls == [(TENANT, AGENT, COLLECTION_HISTORICAL)]


def test_historicalFailureDoesNotBlockCurrentCollections(store, index, monkeypatch):
    """历史集合构建失败只标 historical_error；当前主体/事实集合照常可用。"""
    _key, _old, _current = _seed(store)
    monkeypatch.setenv(ENV_D26, "on")

    def _boom(*args, **kwargs):
        raise RuntimeError("history down")

    monkeypatch.setattr(store, "historicalFacts", _boom)
    stats = index.ensure_indexed(store, TENANT, AGENT)
    assert stats["historical_count"] == 0
    assert "history down" in stats["historical_error"], "失败必须显式暴露，不得静默"
    hits = index.search("当前 供应商 丙公司", TENANT, AGENT,
                        collection=COLLECTION_FACTS)
    assert hits, "历史集合失败不得拖垮当前事实集合"


def test_metricsTracksVectorPath():
    from neurova.knowledge.retrieval_metrics import RetrievalMetrics

    metrics = RetrievalMetrics()
    metrics.recordSeedRecall(
        exactHits=0, semanticCandidates=1, wouldAnchors=1, usedAnchors=1,
        latencyMs=1.0, indexRows=1, truncated=False)
    metrics.recordTemporalRewrite(
        triggered=True, rewritten=1, historicalHits=1, currentUsed=True,
        latencyMs=1.0, vectorPath=True)
    snapshot = metrics.snapshot()
    assert snapshot["temporal_rewrite"]["vector_paths"] == 1
