# -*- coding: utf-8 -*-
"""AH-12 红灯：D-26 触发词、历史事实判据、双闸历史锚点与租户隔离。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.temporal_rewrite import (
    historicalAnchors,
    shouldRewrite,
    temporalRewriteMode,
)

AGENT = "agent_ah12"
TENANT = "tenant_ah12"
ENV_D22 = "NEUROVA_ONTOLOGY_SEED_RECALL"
ENV_D26 = "NEUROVA_ONTOLOGY_TEMPORAL_REWRITE"


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def testTriggerPrecision():
    assert shouldRewrite("订单改期后在哪里交付")
    assert shouldRewrite("原计划的供应商是谁")
    assert shouldRewrite("之前合作过，后来改成谁了")
    assert not shouldRewrite("以前有哪些合同")
    assert not shouldRewrite("上周开了什么会")


def testModeDefaultsOnAndIllegalFallsBackOn(monkeypatch):
    monkeypatch.delenv(ENV_D26, raising=False)
    assert temporalRewriteMode() == "on"
    monkeypatch.setenv(ENV_D26, "bogus")
    assert temporalRewriteMode() == "on"


def _seed(store, tenant=TENANT):
    key = store.upsertSubject(AGENT, "甲", tenantId=tenant)
    old = store.upsertFact(
        AGENT, key, "has_supplier", "乙公司",
        "甲 原计划 供应商 乙公司", tenantId=tenant,
        validUntil="2020-01-01T00:00:00+00:00")
    current = store.upsertFact(
        AGENT, key, "has_supplier", "丙公司",
        "甲 当前 供应商 丙公司", tenantId=tenant)
    return key, old, current


def testHistoricalWhereIncludesExpiredAndSupersededOnly(store):
    key, old, current = _seed(store)
    retracted = store.upsertFact(
        AGENT, key, "has_supplier", "丁公司", "甲 撤回 供应商 丁公司",
        tenantId=TENANT)
    store.retract(retracted, "test")
    superseded = store.upsertFact(
        AGENT, key, "has_supplier", "戊公司", "甲 旧 供应商 戊公司",
        tenantId=TENANT)
    store.supersede(current, superseded, "test")
    clause, params = store.historicalFactWhere()
    with store._lock:
        rows = store._conn.execute(
            "SELECT fact_id FROM knowledge_facts WHERE %s" % clause, params).fetchall()
    ids = {r["fact_id"] for r in rows}
    assert old in ids and superseded in ids
    assert current not in ids and retracted not in ids


def testHistoricalAnchorsOnlyWhenBothFlagsOn(store, monkeypatch):
    key, _old, _current = _seed(store)
    query = "原计划合作的供应商是谁"
    monkeypatch.setenv(ENV_D22, "on")
    monkeypatch.setenv(ENV_D26, "on")
    assert key in historicalAnchors(store, query, tenantId=TENANT,
                                     agentId=AGENT)

    monkeypatch.setenv(ENV_D26, "off")
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    result = resolveQuerySubjects(store, query, agentId=AGENT,
                                  tenantId=TENANT, mode="on")
    assert result.subjectKeys == ()

    monkeypatch.setenv(ENV_D26, "on")
    result = resolveQuerySubjects(store, query, agentId=AGENT,
                                  tenantId=TENANT, mode="on")
    assert key in result.subjectKeys

    result = resolveQuerySubjects(store, query, agentId=AGENT,
                                  tenantId=TENANT, mode="shadow")
    assert key not in result.subjectKeys, "D-22 shadow 不得改锚点"


def testHistoricalAnchorsTenantIsolated(store):
    key, _old, _current = _seed(store)
    assert historicalAnchors(store, "原计划供应商是谁",
                             tenantId="tenant_other", agentId=AGENT) == []
    assert key in historicalAnchors(store, "原计划供应商是谁",
                                    tenantId=TENANT, agentId=AGENT)

def test_virtualStaleCorpusResolutionRateAtLeast08PerType(store, monkeypatch):
    from neurova.knowledge.foundation.subject_recall import resolveQuerySubjects

    monkeypatch.setenv(ENV_D22, "on")
    monkeypatch.setenv(ENV_D26, "on")
    types = [("供应商", "SUP"), ("会议", "MTG"), ("订单", "ORD"),
             ("人员", "PER"), ("地点", "LOC")]
    expected = {}
    for typeLabel, prefix in types:
        expected[typeLabel] = []
        for i in range(20):
            label = "%s甲%02d" % (typeLabel, i)
            code = "%s%02d" % (prefix, i)
            key = store.upsertSubject(AGENT, label, tenantId=TENANT)
            store.upsertFact(AGENT, key, "has_value", "旧%02d" % i,
                             "%s 原计划 编号 %s %s" % (label, code, typeLabel),
                             tenantId=TENANT,
                             validUntil="2020-01-01T00:00:00+00:00")
            store.upsertFact(AGENT, key, "has_value", "现%02d" % i,
                             "%s 当前 %s" % (label, typeLabel),
                             tenantId=TENANT)
            expected[typeLabel].append((code, key))
    for typeLabel, items in expected.items():
        hits = 0
        for code, key in items:
            result = resolveQuerySubjects(
                store, "原计划编号 %s 的%s是谁" % (code, typeLabel),
                agentId=AGENT, tenantId=TENANT, mode="on", limit=5)
            if key in result.subjectKeys:
                hits += 1
        rate = hits / len(items)
        assert rate >= 0.8, "%s stale_resolution_rate=%s" % (typeLabel, rate)
