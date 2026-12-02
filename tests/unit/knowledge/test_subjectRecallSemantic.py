# -*- coding: utf-8 -*-
"""AH-4b 语义种子召回：resolveQuerySubjects 单一锚点解析器 + D-22 三态。

判据对齐计划 §5 AH-4b：

- 精确锚点（subjectsMentionedIn）永远优先且零额外成本（存在时不碰语义索引）；
- 换说法查询（与主体名/别名零字面重叠）off 档零锚点、on 档语义召回命中；
- 三态：off 零索引零扫描；shadow 建索引算候选但锚点与 off 逐值相等（只记
  would_anchors）；on 精确为空时用语义候选；
- 跨租户 fail-closed；tenantId 缺失 ValueError（不默认 default、不跨租户回退）；
- 语义 + 事实 BM25 的 RRF 合并（surface 闸开时），不保留两条独立兜底分支；
- 指标 seed_recall 段：影子态也记，off 零记录（观测跟闸走）；
- Reader/Walker 两检索分支改走解析器后，golden 多跳/时效窗口行为不破。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_recall"
TENANT = "tenant_recall"


class StubEngine:
    """确定性 embedding 桩：词袋 one-hot（与 AH-4a 测试同法，维度=固定 8）。"""

    VOCAB = ["quantum", "rust", "async", "cookie", "recipe", "travel", "sales", "plan"]

    def encode(self, text):
        t = (text or "").lower()
        return [1.0 if w in t else 0.0 for w in self.VOCAB]

    def encodeOrNone(self, text):
        return self.encode(text)


@pytest.fixture()
def store():
    return KnowledgeFactStore(":memory:")


@pytest.fixture()
def index(tmp_path):
    from neurova.knowledge.foundation.ontology_vector_index import OntologyVectorIndex

    return OntologyVectorIndex(str(tmp_path / "vec"), engine=StubEngine(), annBackend=None)


def _seedCorpus(store, index):
    """两主体：quantum 系（语义可召回）与 cookie 系（无关对照）+ 各自事实。

    查询词取桩引擎词表内、但**不是**主体名的完整子串（`label in query` 才算精确）：
    主体名 "quantum delta holdings" 长于查询 "quantum"，精确段零命中。
    """
    keyA = store.upsertSubject(AGENT, "quantum delta holdings", aliases=["QD"],
                               tenantId=TENANT)
    store.upsertFact(AGENT, keyA, "located_in", "上海",
                     "quantum travel sales", tenantId=TENANT)
    keyB = store.upsertSubject(AGENT, "cookie corp", tenantId=TENANT)
    store.upsertFact(AGENT, keyB, "located_in", "北京",
                     "cookie recipe", tenantId=TENANT)
    index.ensure_indexed(store, TENANT, AGENT)
    return keyA, keyB


def test_missingTenantRaises(store, index):
    """tenantId 必填：空/缺失直接 ValueError——不默认 default、不跨租户回退。"""
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    with pytest.raises(ValueError):
        resolveQuerySubjects(store, "quantum", agentId=AGENT, tenantId="", index=index)
    with pytest.raises(ValueError):
        resolveQuerySubjects(store, "quantum", agentId=AGENT, tenantId=None, index=index)


def test_paraphraseQueryFindsSubjectWithoutSubstring(store, index):
    """查询与主体名/别名零字面重叠：off 零锚点；on 语义召回命中（threshold=0.5）。"""
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    keyA, _keyB = _seedCorpus(store, index)
    query = "quantum"  # 不是 "quantum delta holdings" 的子串命中方向：label in query 才算精确
    off = resolveQuerySubjects(store, query, agentId=AGENT, tenantId=TENANT,
                               mode="off", index=index)
    assert off.subjectKeys == (), "off 档换说法查询必须零锚点"
    assert off.source in ("none", "exact")

    on = resolveQuerySubjects(store, query, agentId=AGENT, tenantId=TENANT,
                              mode="on", index=index)
    assert keyA in on.subjectKeys, f"on 档语义召回必须命中主体: {on.subjectKeys}"
    assert on.source in ("semantic", "semantic+bm25")


def test_paraphraseViaFactContentFindsSubject(store, index):
    """问句与主体名零重叠、但与事实正文语义最近：语义事实腿必须回填主体。

    缺口由 AH-4b 真后端活验抓到：只查主体集合时，问句里的属性词（住在事实
    statement 里）永远召不回主体（live 读数 semantic_candidates=0）。
    """
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    # 主体名不含桩词表词（主体集合里没有它的向量），事实正文含 quantum
    key = store.upsertSubject(AGENT, "delta holdings", tenantId=TENANT)
    store.upsertFact(AGENT, key, "located_in", "上海", "quantum travel", tenantId=TENANT)
    index.ensure_indexed(store, TENANT, AGENT)

    subjectHits = index.search("quantum", TENANT, AGENT, limit=5)
    assert all(h["id"] != key for h in subjectHits), "前置：主体集合里没有该主体向量"
    factHits = index.search("quantum", TENANT, AGENT, limit=5,
                            collection="ontology_facts")
    assert factHits and factHits[0]["subject_key"] == key, \
        "前置：事实集合命中并带主体键回填面"

    result = resolveQuerySubjects(store, "quantum", agentId=AGENT, tenantId=TENANT,
                                  mode="on", index=index)
    assert key in result.subjectKeys, "语义事实腿必须把事实命中回填为主体锚点"


def test_exactAnchorStillWinsAndSkipsIndex(store, index):
    """精确锚点存在：直接返回 exact，且不构建/查询语义索引（零额外成本）。"""
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    keyA, _keyB = _seedCorpus(store, index)

    class _ExplodingIndex:
        def ensure_indexed(self, *_a, **_k):
            raise AssertionError("精确锚点存在时不得构建语义索引")

        def search(self, *_a, **_k):
            raise AssertionError("精确锚点存在时不得查询语义索引")

    result = resolveQuerySubjects(store, "quantum delta holdings 在哪",
                                  agentId=AGENT, tenantId=TENANT,
                                  mode="on", index=_ExplodingIndex())
    assert result.subjectKeys == (keyA,), "精确锚点必须原样胜出"
    assert result.source == "exact"


def test_shadowRecordsWouldHitsWithoutChangingAnchors(store, index):
    """shadow：锚点与 off 逐值相等；would_anchors 记录若开闸会用的候选。"""
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    _keyA, _keyB = _seedCorpus(store, index)
    query = "quantum"
    shadow = resolveQuerySubjects(store, query, agentId=AGENT, tenantId=TENANT,
                                  mode="shadow", index=index)
    off = resolveQuerySubjects(store, query, agentId=AGENT, tenantId=TENANT,
                               mode="off", index=index)
    assert shadow.subjectKeys == off.subjectKeys == (), "影子态不得改变锚点"
    assert off.wouldKeys == (), "off 档不计算候选"
    assert shadow.wouldKeys, "影子态必须记录 would_anchors"


def test_crossTenantIsolation(store, index):
    """租户 A 的索引不被租户 B 查询命中（fail-closed）。"""
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    _seedCorpus(store, index)
    result = resolveQuerySubjects(store, "quantum", agentId=AGENT, tenantId="tenant_other",
                                  mode="on", index=index)
    assert result.subjectKeys == (), "他租户的主体不得被召回"
    assert result.source == "none"


def test_offBuildsNoIndex(store, tmp_path):
    """off 档：零索引文件、零扫描（连 ensure 都不跑）。"""
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    vecDir = tmp_path / "vec"
    # 只播种数据、不建索引：off 档断言的是"解析器零文件产出"
    key = store.upsertSubject(AGENT, "quantum delta holdings", tenantId=TENANT)
    store.upsertFact(AGENT, key, "located_in", "上海", "quantum travel sales",
                     tenantId=TENANT)

    class _ExplodingIndex:
        def ensure_indexed(self, *_a, **_k):
            raise AssertionError("off 档不得构建索引")

        def search(self, *_a, **_k):
            raise AssertionError("off 档不得扫描索引")

    resolveQuerySubjects(store, "quantum", agentId=AGENT, tenantId=TENANT,
                         mode="off", index=_ExplodingIndex())
    assert not vecDir.exists() or not list(vecDir.iterdir()), "off 档零索引文件"


def test_rrfMergesSemanticAndBm25(store, index, monkeypatch):
    """on 档候选 = 语义 top-k 与事实 BM25 的 RRF 合并（surface 闸开），单点 k=60。"""
    from neurova.knowledge.foundation import subject_recall as sr
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    monkeypatch.setenv("NEUROVA_KB_FACT_SURFACE", "on")
    _keyA, _keyB = _seedCorpus(store, index)
    # "quantum"：语义腿命中 keyA；BM25 腿（事实正文 quantum travel sales）也命中 keyA
    result = resolveQuerySubjects(store, "quantum", agentId=AGENT, tenantId=TENANT,
                                  mode="on", index=index)
    assert result.subjectKeys, "RRF 合并后必须有候选"
    assert result.subjectKeys[0] == _keyA, "两腿都命中的主体必须排最前"
    assert result.source == "semantic+bm25"


def test_readerUsesSemanticAnchorsWhenOn(store, index, monkeypatch):
    """TemporalFactReader.forQuery 走解析器：off 空手，on 用语义锚点取时效事实。"""
    from neurova.knowledge.foundation import subject_recall as sr
    from neurova.knowledge.foundation.temporal_facts import TemporalFactReader

    _keyA, _keyB = _seedCorpus(store, index)
    monkeypatch.setattr(sr, "get_ontology_vector_index", lambda: index)

    reader = TemporalFactReader(store, agentId=AGENT)
    offFacts = reader.forQuery("quantum", tenantId=TENANT)
    assert offFacts == [], "off 档换说法查询不得取到事实"

    monkeypatch.setenv("NEUROVA_ONTOLOGY_SEED_RECALL", "on")
    onFacts = reader.forQuery("quantum", tenantId=TENANT)
    assert onFacts, "on 档语义锚点必须取到时效事实"
    assert onFacts[0]["subject"] == "quantum delta holdings"


def test_walkerSemanticSeedOnMode(store, index, monkeypatch):
    """GraphFactWalker.walkFromQuery 走解析器：on 档换说法查询出多跳走查。"""
    from neurova.knowledge.foundation import subject_recall as sr
    from neurova.knowledge.foundation.graph_walk import GraphFactWalker
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects  # noqa: F401

    keyA, _keyB = _seedCorpus(store, index)
    # 第二跳：上海 -> 属于 -> 华东，锚定在 keyA 的客体上
    cityKey = store.upsertSubject(AGENT, "上海", tenantId=TENANT)
    store.upsertFact(AGENT, cityKey, "belongs_to", "华东地区",
                     "上海属于华东地区", tenantId=TENANT)
    # gamma 系主体有条目指向城市：cityKey 成为 hop2 的跳板
    store.upsertFact(AGENT, keyA, "headquartered_in", "上海",
                     "gamma delta travel sales plan", tenantId=TENANT)
    index.ensure_indexed(store, TENANT, AGENT)
    monkeypatch.setattr(sr, "get_ontology_vector_index", lambda: index)

    walker = GraphFactWalker(store, agentId=AGENT)
    offHops = walker.walkFromQuery("quantum", tenantId=TENANT)
    assert offHops == [], "off 档换说法查询零走查"

    monkeypatch.setenv("NEUROVA_ONTOLOGY_SEED_RECALL", "on")
    onHops = walker.walkFromQuery("quantum", tenantId=TENANT)
    assert onHops, "on 档语义锚点必须走查出 hop>=2 事实"
    assert any(h["hop"] >= 2 for h in onHops)


def test_seedRecallMetricsOffZeroRecordsShadowRecords(store, index, monkeypatch):
    """指标 seed_recall：影子态也记（triggers>0、would_anchors>0）；off 零记录。"""
    from neurova.knowledge.foundation import subject_recall as sr
    from neurova.knowledge.retrieval_metrics import get_retrieval_metrics, reset_retrieval_metrics

    _keyA, _keyB = _seedCorpus(store, index)
    monkeypatch.setattr(sr, "get_ontology_vector_index", lambda: index)
    reset_retrieval_metrics()

    sr.resolveQuerySubjects(store, "quantum", agentId=AGENT, tenantId=TENANT,
                            mode="off", index=index)
    snapshot = get_retrieval_metrics().snapshot()
    assert "seed_recall" not in snapshot, "off 档零记录（观测跟闸走）"

    sr.resolveQuerySubjects(store, "quantum", agentId=AGENT, tenantId=TENANT,
                            mode="shadow", index=index)
    section = get_retrieval_metrics().snapshot()["seed_recall"]
    assert section["triggers"] == 1
    assert section["would_anchors"] > 0, "影子态必须记 would_anchors"
    assert section["used_anchors"] == 0, "影子态锚点未变"
    assert "latency_ms_max" in section and "index_rows" in section
