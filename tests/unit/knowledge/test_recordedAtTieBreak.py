# -*- coding: utf-8 -*-
"""recorded_at 并列时的稳定次序：一律以 rowid（写入序）作 tie-break。

`fact_id` 是 uuid4，不能当写入序；同一微秒内两条事实并列时，按 fact_id
排序等于随机选一条。判据覆盖 AH-11 §5 登记的叙述/最新偏好读面，以及同契约的
`factsByIds`/冲突候选读面；排序方向保持不变，只补 rowid。
"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_tiebreak"
TENANT = "tenant_tiebreak"
STAMP = "2026-01-01T00:00:00+00:00"


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def _relabel(store, old, new, oldId, newId):
    with store._lock, store._conn:
        store._conn.execute(
            "UPDATE knowledge_facts SET fact_id = ? WHERE fact_id = ?", (oldId, old))
        store._conn.execute(
            "UPDATE knowledge_facts SET fact_id = ? WHERE fact_id = ?", (newId, new))


def _pair(store, *, oldId="fact_zzz_old", newId="fact_aaa_new"):
    """同主体同谓词两条 active 事实，recorded_at 相同。"""
    key = store.upsertSubject(AGENT, "甲", tenantId=TENANT)
    old = store.upsertFact(AGENT, key, "has_value", "旧值", "甲 旧值",
                           recordedAt=STAMP, tenantId=TENANT)
    new = store.upsertFact(AGENT, key, "has_value", "新值", "甲 新值",
                           recordedAt=STAMP, tenantId=TENANT)
    _relabel(store, old, new, oldId, newId)
    return key, oldId, newId


def _narrativePair(store, key, kid="kid_tie",
                   oldId="fact_zzz_nold", newId="fact_aaa_nnew"):
    old = store.upsertFact(AGENT, key, "about", kid, "旧叙述",
                           qualifier={"generation": 1},
                           recordKind="narrative", sourceTurnId="entry:" + kid,
                           recordedAt=STAMP, tenantId=TENANT)
    new = store.upsertFact(AGENT, key, "about", kid, "新叙述",
                           qualifier={"generation": 2},
                           recordKind="narrative", sourceTurnId="entry:" + kid,
                           recordedAt=STAMP, tenantId=TENANT)
    _relabel(store, old, new, oldId, newId)
    return oldId, newId


def test_latestFactsByPredicateKeepsOneRowPerSubjectOnTie(store):
    _key, _old, newId = _pair(store)
    rows = store.latestFactsByPredicate(AGENT, "has_value", tenantId=TENANT)
    assert [row["fact_id"] for row in rows] == [newId], \
        "并列时必须只留写入序最新的一条，不得一个主体返回两行"


def test_searchableFactsOrdersByWriteSequenceOnTie(store):
    _key, oldId, newId = _pair(store, oldId="fact_aaa_old", newId="fact_zzz_new")
    ids = {oldId, newId}
    ordered = [row["fact_id"] for row in store.searchableFacts(
        agentId=AGENT, tenantId=TENANT) if row["fact_id"] in ids]
    assert ordered == [newId, oldId], \
        "最新写入在前；fact_id 字母序不得冒充写入序"


def test_narrativeFactForEntryTakesNewestWriteOnTie(store):
    key, _old, _new = _pair(store, oldId="fact_aaa_old", newId="fact_zzz_new")
    _oldNarr, newId = _narrativePair(
        store, key, oldId="fact_aaa_nold", newId="fact_zzz_nnew")
    assert store.narrativeFactForEntry("kid_tie")["fact_id"] == newId, \
        "同 recorded_at 取最新一代（rowid DESC），不是 fact_id 最小"


def test_activeNarrativeFactKeepsItsAscendingDirection(store):
    key, _old, _new = _pair(store)
    oldId, _newId = _narrativePair(store, key)
    assert store.activeNarrativeFact(
        AGENT, "kid_tie", tenantId=TENANT)["fact_id"] == oldId, \
        "该读面原为升序；tie-break 只补 rowid，不改变方向"


def test_activeNarrativeFactsOrdersByWriteSequence(store):
    key, _old, _new = _pair(store)
    oldId, newId = _narrativePair(store, key)
    ids = {oldId, newId}
    ordered = [row["fact_id"] for row in store.activeNarrativeFacts(AGENT)
               if row["fact_id"] in ids]
    assert ordered == [oldId, newId], "升序列表以 rowid 续排"


def test_factsByIdsOrdersByWriteSequenceOnTie(store):
    _key, oldId, newId = _pair(store)
    rows = store.factsByIds([newId, oldId])
    assert [row["fact_id"] for row in rows] == [oldId, newId], \
        "同 recorded_at 按 rowid 升序，输入顺序不得决定输出"


def test_candidateFactsForConflictOrdersByWriteSequenceOnTie(store):
    _pair(store)
    rows = store.candidateFactsForConflict("甲", "has_value", tenantId=TENANT)
    assert [row["fact_id"] for row in rows] == ["fact_zzz_old", "fact_aaa_new"], \
        "冲突候选按写入序升序，供裁决算法稳定遍历"


def test_conflictAdviceCandidatesFollowWriteOrder(store):
    from neurova.knowledge.ontology.conflict_advice import adviseConflict

    key, oldId, newId = _pair(store)
    advice = adviseConflict(store, TENANT, key, "has_value", strategy="manual_review")
    assert [item["factId"] for item in advice["candidates"]] == [oldId, newId],         "候选列表按写入序稳定排序，不按 uuid 字母序"


def test_conflictAdviceLatestUsesRowidOnTie(store):
    from neurova.knowledge.ontology.conflict_advice import adviseConflict

    key, _oldId, newId = _pair(store)
    advice = adviseConflict(store, TENANT, key, "has_value", strategy="latest")
    assert advice["evidence"] == [newId],         "latest 策略在 recorded_at 并列时取最新写入（rowid），不取 uuid 最大"


def test_graphWalkOrdersHopLeavesByWriteSequenceOnTie(store):
    from neurova.knowledge.foundation.graph_walk import GraphFactWalker, GraphWalkConfig

    root = store.upsertSubject(AGENT, "甲根", tenantId=TENANT)
    left = store.upsertSubject(AGENT, "乙左", tenantId=TENANT)
    right = store.upsertSubject(AGENT, "丙右", tenantId=TENANT)
    store.upsertFact(AGENT, root, "to", "乙左", "甲根 乙左",
                     recordedAt=STAMP, tenantId=TENANT)
    store.upsertFact(AGENT, root, "to", "丙右", "甲根 丙右",
                     recordedAt=STAMP, tenantId=TENANT)
    older = store.upsertFact(AGENT, left, "at", "旧终点", "乙左 旧终点",
                             recordedAt=STAMP, tenantId=TENANT)
    newer = store.upsertFact(AGENT, right, "at", "新终点", "丙右 新终点",
                             recordedAt=STAMP, tenantId=TENANT)
    _relabel(store, older, newer, "fact_aaa_hopold", "fact_zzz_hopnew")
    walker = GraphFactWalker(
        store, agentId=AGENT,
        config=GraphWalkConfig(enabled=True, maxHops=2, limit=10))
    rows = walker.walkFromQuery("甲根", maxHops=2, limit=10, tenantId=TENANT)
    ids = [row["id"] for row in rows]
    assert ids.index("fact_zzz_hopnew") < ids.index("fact_aaa_hopold"),         "并列 recorded_at 的叶子按 rowid DESC 排序；fact_id 字母序不得冒充写入序"
