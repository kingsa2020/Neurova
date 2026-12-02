# -*- coding: utf-8 -*-
"""AH-5 共享实体扩展通道：反向事实 / 兄弟事实 + 租户/时效/推导/预算判据。

判据对齐计划 §6 AH-5（D-AH5=B，默认 shadow）：

- **反向事实**：种子作为客体（`A located_in C`，锚定 C）——单向走查从 C 出发
  零命中（C 无出边），共享扩展必须把 A 的事实带回来；
- **兄弟事实**：`A located_in C`、`B located_in C`，从 A 出发必须带回 B 的事实
  （通过共享客体 C 的入边）；
- **过滤三件**：过期事实、观察态推导事实、他租户事实一律不进扩展；两租户同名
  主体时本租户扩展只含本租户事实；
- **预算**：`maxFactsPerSeed` / `limit` 生效，不无界扩展；
- **接线**：D-23 shadow 档 `graphRanks` 与 off 逐值相等（候选只记指标不并入）；
  on 档扩展条目的 entry 并入（复用图权重，不加第二权重）；
- **迁移**：v60 `idx_fact_object_norm` 表达式索引存在且重开库幂等。
"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.graph_walk import GraphFactWalker
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_shared"
TENANT = "tenant_shared"
OTHER_TENANT = "tenant_other"


@pytest.fixture()
def store():
    return KnowledgeFactStore(":memory:")


def _subject(store, label, tenant=TENANT, aliases=None):
    return store.upsertSubject(AGENT, label, aliases=aliases, tenantId=tenant)


def _fact(store, key, predicate, obj, content="", tenant=TENANT, **kwargs):
    return store.upsertFact(AGENT, key, predicate, obj, content, tenantId=tenant,
                            **kwargs)


def _admit(store, subject, predicate, obj, mediumRef, tenant=TENANT):
    content = "%s %s %s" % (subject, predicate, obj)
    return productionAdmissionGate(store).admit(AdmissionRequest(
        agentId=AGENT, tenantId=tenant, subjectLabel=subject,
        predicateTermId=predicate, objectTerm=obj, content=content,
        assertions=[{"actorType": "pipeline", "actorId": "unit",
                     "mediumRef": mediumRef, "statementText": content}],
    )).factId


def _seed(store):
    """A located_in 丙园区；B located_in 丙园区；C=丙园区（无出边）。"""
    keyA = _subject(store, "甲公司")
    keyB = _subject(store, "乙公司")
    keyC = _subject(store, "丙园区")
    factA = _fact(store, keyA, "located_in", "丙园区", "甲公司在丙园区")
    factB = _fact(store, keyB, "located_in", "丙园区", "乙公司在丙园区")
    return keyA, keyB, keyC, factA, factB


def test_sharedEntityReachesReverseFact(store):
    """种子作客体：单向走查零命中，共享扩展必须带回反向事实。"""
    _keyA, _keyB, keyC, factA, factB = _seed(store)
    walker = GraphFactWalker(store, agentId=AGENT)

    assert walker.walkFromQuery("丙园区", tenantId=TENANT) == [], \
        "前置：单向走查从客体出发零命中（C 无出边）"

    facts = walker.expandSharedEntities([keyC], tenantId=TENANT)
    ids = [f["id"] for f in facts]
    assert factA in ids and factB in ids, f"反向事实（种子作客体）必须返回: {ids}"
    assert all(f.get("via") == "shared_entity" for f in facts), \
        "扩展事实必须带 via=shared_entity"
    assert all(f.get("shared_role") in ("reverse", "sibling") for f in facts)


def test_sharedEntityReachesSiblingFact(store):
    """兄弟事实：A 的共享客体 C 的入边（B located_in C）必须把 B 的事实带回。"""
    keyA, _keyB, _keyC, _factA, factB = _seed(store)
    walker = GraphFactWalker(store, agentId=AGENT)
    facts = walker.expandSharedEntities([keyA], tenantId=TENANT)
    ids = [f["id"] for f in facts]
    assert factB in ids, f"兄弟事实（共享客体丙园区）必须返回 B 的事实: {ids}"


def test_sharedExpansionRespectsValidityTenantDerived(store):
    """过期 / 观察态推导 / 他租户事实一律不进扩展；两租户同名主体互不串。"""
    _keyA, keyB, keyC, factA, factB = _seed(store)
    # 过期事实用不同客体——同三元组会命中 upsertFact 的"补齐窗口"语义，把 factB 一并过期
    expired = _fact(store, keyB, "located_in", "旧园区", "",
                    validUntil="2000-01-01T00:00:00+00:00")
    keyY = _subject(store, "丁公司", tenant=OTHER_TENANT)
    factY = _fact(store, keyY, "located_in", "丙园区", "", tenant=OTHER_TENANT)
    derived = _fact(store, keyB, "located_in", "丁园区", "乙公司在丁园区")
    store._derivationLedger.recordDerivation(
        derived, [factA], {"rule_id": "unit-rule"})

    walker = GraphFactWalker(store, agentId=AGENT)
    facts = walker.expandSharedEntities([keyC], tenantId=TENANT)
    ids = [f["id"] for f in facts]
    assert factA in ids and factB in ids
    assert expired not in ids, "过期事实不得进扩展"
    assert derived not in ids, "观察态推导事实不得进扩展"
    assert factY not in ids, "他租户事实不得进扩展"


def test_budgetCaps(store):
    """预算：maxFactsPerSeed / limit 生效，不无界扩展。"""
    _keyA, _keyB, keyC, _factA, _factB = _seed(store)
    for i in range(3):
        extraKey = _subject(store, "戊公司%d" % i)
        _fact(store, extraKey, "located_in", "丙园区")

    walker = GraphFactWalker(store, agentId=AGENT)
    perSeed = walker.expandSharedEntities([keyC], tenantId=TENANT, maxFactsPerSeed=1)
    assert len(perSeed) <= 1, f"maxFactsPerSeed 必须生效: {len(perSeed)}"
    capped = walker.expandSharedEntities([keyC], tenantId=TENANT, limit=2)
    assert len(capped) <= 2, f"limit 必须生效: {len(capped)}"


def test_missingTenantFailsClosed(store):
    """缺租户 fail-closed：空结果，不默认 default、不跨租户回退。"""
    _keyA, _keyB, keyC, _factA, _factB = _seed(store)
    walker = GraphFactWalker(store, agentId=AGENT)
    assert walker.expandSharedEntities([keyC], tenantId="") == []
    assert walker.expandSharedEntities([keyC], tenantId=None) == []


def _shadowContext(tenant=TENANT):
    from types import SimpleNamespace

    return SimpleNamespace(query="丙园区", metadata={"tenant_id": tenant}, limit=5)


def test_shadowDoesNotChangeRanks(store, monkeypatch):
    """D-23 shadow：graphRanks 与 off 逐值相等（候选只记指标不并入）。"""
    from neurova.agent.knowledge_retriever_adapter import KnowledgeRetrieverAdapter
    from neurova.knowledge.retrieval_metrics import (
        get_retrieval_metrics,
        reset_retrieval_metrics,
    )

    _subject(store, "甲公司")
    _subject(store, "乙公司")
    _subject(store, "丙园区")
    _admit(store, "甲公司", "located_in", "丙园区", "entry:e1")
    _admit(store, "乙公司", "located_in", "丙园区", "entry:e2")

    walker = GraphFactWalker(store, agentId=AGENT)
    adapter = KnowledgeRetrieverAdapter(repo=None, graphWalker=walker)
    reset_retrieval_metrics()

    monkeypatch.setenv("NEUROVA_ONTOLOGY_SHARED_EXPANSION", "off")
    offRanks, _offSupport, _w = adapter._graphRoute(_shadowContext(), None, 5)
    assert "shared_expansion" not in get_retrieval_metrics().snapshot(), \
        "off 档零记录（观测跟闸走）"

    monkeypatch.setenv("NEUROVA_ONTOLOGY_SHARED_EXPANSION", "shadow")
    shadowRanks, _shadowSupport, _w2 = adapter._graphRoute(_shadowContext(), None, 5)
    assert shadowRanks == offRanks, "影子态不得改 graphRanks"
    section = get_retrieval_metrics().snapshot()["shared_expansion"]
    assert section["triggers"] > 0
    assert section["candidates"] > 0, "影子态候选必须记账"


def test_onMergesSharedEntries(store, monkeypatch):
    """on 档：共享扩展条目的 entry 并入 graphRanks（复用图权重，不加第二权重）。"""
    from neurova.agent.knowledge_retriever_adapter import KnowledgeRetrieverAdapter

    _subject(store, "甲公司")
    _subject(store, "乙公司")
    _subject(store, "丙园区")
    _admit(store, "甲公司", "located_in", "丙园区", "entry:e1")
    _admit(store, "乙公司", "located_in", "丙园区", "entry:e2")

    walker = GraphFactWalker(store, agentId=AGENT)
    adapter = KnowledgeRetrieverAdapter(repo=None, graphWalker=walker)
    monkeypatch.setenv("NEUROVA_ONTOLOGY_SHARED_EXPANSION", "off")
    offRanks, _s, offWeight = adapter._graphRoute(_shadowContext(), None, 5)
    assert "e2" not in [rank[0] for rank in offRanks]

    monkeypatch.setenv("NEUROVA_ONTOLOGY_SHARED_EXPANSION", "on")
    onRanks, onSupport, onWeight = adapter._graphRoute(_shadowContext(), None, 5)
    assert "e2" in [rank[0] for rank in onRanks], f"on 档 B 的条目必须并入: {onRanks}"
    assert onWeight == offWeight, "复用图权重，不加第二权重"
    assert any(item.get("via") == "shared_entity"
               for item in onSupport.get("e2", [])), \
        "并入条目的 support 必须标明共享实体来路"


def test_v60ObjectNormIndexIdempotent(tmp_path):
    """v60 表达式索引存在；重开旧库重复应用迁移幂等（IF NOT EXISTS）。"""
    path = str(tmp_path / "knowledge_facts.db")
    first = KnowledgeFactStore(path)
    rows = first._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
        " AND name='idx_fact_object_norm'").fetchall()
    assert rows, "v60 idx_fact_object_norm 必须存在"
    first.close()

    second = KnowledgeFactStore(path)  # 重复应用迁移链
    rows = second._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
        " AND name='idx_fact_object_norm'").fetchall()
    assert rows, "重复应用后索引仍在"
    second.close()
