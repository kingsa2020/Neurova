# -*- coding: utf-8 -*-
"""O4：源条件化冲突裁决（显式 SourceProfile，近平局留人工）。"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.conflict_judge import KnowledgeConflictJudge
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.source_profile import SourceProfile


@pytest.fixture
def store(tmp_path):
    instance = KnowledgeFactStore(str(tmp_path / "source_conflict.db"))
    yield instance
    instance.close()


def _facts(store):
    key = store.upsertSubject("default", "神经瓦")
    older = store.upsertFact(
        "default", key, "version", "1.0", "旧说法",
        recordedAt="2026-01-01T00:00:00+00:00",
    )
    newer = store.upsertFact(
        "default", key, "version", "2.0", "新说法",
        recordedAt="2026-06-01T00:00:00+00:00",
    )
    for factId in (older, newer):
        store.setEvidenceState(factId, "evidenced")
    return older, newer


def testHigherTrustSourceWinsWithBasis(store):
    older, newer = _facts(store)
    judge = KnowledgeConflictJudge(store)
    profiles = {
        older: SourceProfile(sourceType="crm", trust=0.2),
        newer: SourceProfile(sourceType="erp", trust=0.9),
    }

    conflicts = judge.record("神经瓦", "version", profiles=profiles)

    assert conflicts[0]["status"] == "auto_resolved"
    assert conflicts[0]["recommended_policy"] == "source_trust"
    assert "trust" in conflicts[0]["policy_basis"]
    assert store.fact(older)["status"] == "superseded"
    assert store.fact(newer)["status"] == "active"


def testNearTieLeavesConflictPending(store):
    older, newer = _facts(store)
    judge = KnowledgeConflictJudge(store)
    profiles = {
        older: SourceProfile(sourceType="crm", trust=0.51),
        newer: SourceProfile(sourceType="erp", trust=0.50),
    }

    conflicts = judge.record("神经瓦", "version", profiles=profiles)

    assert conflicts[0]["status"] == "pending"
    assert conflicts[0]["recommended_policy"] == "manual"
    assert store.fact(older)["status"] == "active"
    assert store.fact(newer)["status"] == "active"


def testProfilesDerivedFromFactQualifier(store):
    key = store.upsertSubject("default", "神经瓦")
    older = store.upsertFact(
        "default", key, "version", "1.0", "旧说法",
        recordedAt="2026-01-01T00:00:00+00:00",
        qualifier={"_source_profile": {"sourceType": "crm", "trust": 0.2}},
    )
    newer = store.upsertFact(
        "default", key, "version", "2.0", "新说法",
        recordedAt="2026-06-01T00:00:00+00:00",
        qualifier={"_source_profile": {"sourceType": "erp", "trust": 0.9}},
    )
    for factId in (older, newer):
        store.setEvidenceState(factId, "evidenced")
    judge = KnowledgeConflictJudge(store)

    conflicts = judge.record("神经瓦", "version")

    assert conflicts[0]["recommended_policy"] == "source_trust"
    assert conflicts[0]["status"] == "auto_resolved"
    assert store.fact(older)["status"] == "superseded"
    assert store.fact(newer)["status"] == "active"


def testSourceProfileQualifierDoesNotSplitConflictGroups(store):
    key = store.upsertSubject("default", "神经瓦")
    store.upsertFact(
        "default", key, "version", "1.0", "旧说法",
        qualifier={"_source_profile": {"sourceType": "crm", "trust": 0.2}},
    )
    store.upsertFact(
        "default", key, "version", "2.0", "新说法",
        qualifier={"_source_profile": {"sourceType": "erp", "trust": 0.9}},
    )
    judge = KnowledgeConflictJudge(store)

    conflicts = judge.detect("神经瓦", "version")

    assert len(conflicts) == 1
    assert conflicts[0]["kind"] == "value"


def _seed_history(store, sourceType, outcomes):
    key = store.upsertSubject("default", "%s-history" % sourceType)
    for index, outcome in enumerate(outcomes):
        factId = store.upsertFact(
            "default", key, "hist", "%s-%s" % (sourceType, index),
            "%s %s" % (sourceType, index),
            qualifier={"_source_profile": {"sourceType": sourceType}},
        )
        store.recordAdoption(factId, outcome)


def testTrustInferredFromAdoptionHistory(store):
    _seed_history(store, "crm", ["failure"] * 5)
    _seed_history(store, "erp", ["success"] * 5)
    key = store.upsertSubject("default", "神经瓦")
    older = store.upsertFact(
        "default", key, "version", "1.0", "旧说法",
        qualifier={"_source_profile": {"sourceType": "crm"}},
    )
    newer = store.upsertFact(
        "default", key, "version", "2.0", "新说法",
        qualifier={"_source_profile": {"sourceType": "erp"}},
    )
    for factId in (older, newer):
        store.setEvidenceState(factId, "evidenced")
    judge = KnowledgeConflictJudge(store)

    conflicts = judge.record("神经瓦", "version")

    assert conflicts[0]["recommended_policy"] == "source_trust"
    assert conflicts[0]["status"] == "auto_resolved"
    assert store.fact(newer)["status"] == "active"
    assert store.fact(older)["status"] == "superseded"


def testInsufficientHistoryFallsBackToLegacy(store):
    _seed_history(store, "crm", ["failure"] * 2)
    _seed_history(store, "erp", ["success"] * 2)
    key = store.upsertSubject("default", "神经瓦")
    older = store.upsertFact(
        "default", key, "version", "1.0", "旧说法",
        recordedAt="2026-01-01T00:00:00+00:00",
        qualifier={"_source_profile": {"sourceType": "crm"}},
    )
    newer = store.upsertFact(
        "default", key, "version", "2.0", "新说法",
        recordedAt="2026-06-01T00:00:00+00:00",
        qualifier={"_source_profile": {"sourceType": "erp"}},
    )
    for factId in (older, newer):
        store.setEvidenceState(factId, "evidenced")
    judge = KnowledgeConflictJudge(store)

    conflicts = judge.record("神经瓦", "version")

    assert conflicts[0]["recommended_policy"] == "most_recent"
    assert store.fact(newer)["status"] == "active"


def testNearTieTemporalPrefersLowestLatency():
    from neurova.knowledge.foundation.source_profile import selectSourcePolicy

    verdict = selectSourcePolicy(
        ["slow", "fast"],
        {
            "slow": SourceProfile(sourceType="crm", trust=0.51, latency=2.5),
            "fast": SourceProfile(sourceType="erp", trust=0.50, latency=0.2),
        },
        conflictKind="temporal",
    )

    assert verdict["policy"] == "source_latency"
    assert verdict["winner"] == "fast"
    assert "latency" in verdict["basis"]


def testNearTieValuePrefersFinestKnownGranularity():
    from neurova.knowledge.foundation.source_profile import selectSourcePolicy

    verdict = selectSourcePolicy(
        ["daily", "realtime"],
        {
            "daily": SourceProfile(sourceType="crm", trust=0.51, granularity="daily"),
            "realtime": SourceProfile(sourceType="erp", trust=0.50, granularity="realtime"),
        },
        conflictKind="value",
    )

    assert verdict["policy"] == "source_granularity"
    assert verdict["winner"] == "realtime"


def testNearTieUnknownMetricsStillManual():
    from neurova.knowledge.foundation.source_profile import selectSourcePolicy

    verdict = selectSourcePolicy(
        ["a", "b"],
        {
            "a": SourceProfile(sourceType="crm", trust=0.51, granularity="custom"),
            "b": SourceProfile(sourceType="erp", trust=0.50, granularity="custom2"),
        },
        conflictKind="value",
    )

    assert verdict["policy"] == "manual"
    assert verdict["winner"] is None


def testNoProfilesKeepsLegacyRecencyBehavior(store):
    older, newer = _facts(store)
    judge = KnowledgeConflictJudge(store)

    conflicts = judge.record("神经瓦", "version")

    assert conflicts[0]["recommended_policy"] == "most_recent"
    assert store.fact(older)["status"] == "superseded"
