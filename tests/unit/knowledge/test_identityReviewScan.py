# -*- coding: utf-8 -*-
"""OC-2 存量身份 scan：扫描既有主体灰区对并入待审队列（默认 dry-run，不自动合并）。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.identity.subject_resolver import SubjectResolver


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    yield s
    s.close()


def _reviewSubjects(store):
    a = store.upsertSubject("default", "Order Alpha", tenantId="default")
    b = store.upsertSubject("default", "Order Alpah", tenantId="default")
    return a, b


class TestResolveScanCandidates:
    def test_scanCandidatesSplitsReviewAndAutoBands(self):
        resolver = SubjectResolver()
        subjects = [
            {"subject_key": "k1", "canonical_label": "Order Alpha"},
            {"subject_key": "k2", "canonical_label": "Order Alpah"},
            {"subject_key": "k3", "canonical_label": "CustomerA"},
            {"subject_key": "k4", "canonical_label": "CustomerB"},
            {"subject_key": "k5", "canonical_label": "Totally Different"},
        ]
        result = resolver.scanCandidates(subjects)
        review_pairs = {frozenset((p["left"], p["right"])) for p in result["review"]}
        auto_pairs = {frozenset((p["left"], p["right"])) for p in result["auto"]}
        assert frozenset(("k1", "k2")) in review_pairs
        assert frozenset(("k3", "k4")) in auto_pairs
        assert not any("k5" in pair for pair in review_pairs | auto_pairs)
        for item in result["review"]:
            assert 0.80 <= item["score"] < 0.92


class TestStoreScan:
    def test_scanDryRunDoesNotWriteThenEnqueuesReviewBand(self, store):
        a, b = _reviewSubjects(store)
        dry = store.scanIdentityReviewCandidates(
            "default", tenantId="default", dryRun=True)
        assert dry["dry_run"] is True
        assert dry["candidate_pairs"] == 1
        assert dry["created"] == 0
        assert store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default") == []

        applied = store.scanIdentityReviewCandidates(
            "default", tenantId="default", dryRun=False)
        assert applied["created"] == 1
        pending = store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default")
        assert len(pending) == 1
        assert {pending[0]["left_subject_key"], pending[0]["right_subject_key"]} == {a, b}
        assert pending[0]["origin"] == "scan"
        assert abs(float(pending[0]["similarity"]) - 0.9) < 0.05

        # 幂等：再扫不重复入队
        again = store.scanIdentityReviewCandidates(
            "default", tenantId="default", dryRun=False)
        assert again["created"] == 0
        assert len(store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default")) == 1

    def test_dateKeptPairNotReenqueuedByScan(self, store):
        _a, _b = _reviewSubjects(store)
        store.scanIdentityReviewCandidates("default", tenantId="default", dryRun=False)
        review = store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default")[0]
        store.resolveIdentityReview(
            review["review_id"], "kept", decidedBy="admin", reason="different",
            tenantId="default")
        result = store.scanIdentityReviewCandidates(
            "default", tenantId="default", dryRun=False)
        assert result["created"] == 0
        assert store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default") == []

    def test_scanExcludesKeyedAndCrossTenant(self, store):
        a, b = _reviewSubjects(store)
        keyedA = store.upsertSubject(
            "default", "Keyed Alpha", tenantId="default", externalKey="crm:C001")
        keyedB = store.upsertSubject(
            "default", "Keyed Alphx", tenantId="default", externalKey="crm:C002")
        store.upsertSubject("default", "Order Alphx", tenantId="tenant-b")
        result = store.scanIdentityReviewCandidates(
            "default", tenantId="tenant-b", dryRun=True)
        assert result["subjects_scanned"] == 1
        assert result["candidate_pairs"] == 0
        resultDefault = store.scanIdentityReviewCandidates(
            "default", tenantId="default", dryRun=True)
        assert resultDefault["candidate_pairs"] == 1
        assert all(item["left_subject_key"] not in (keyedA, keyedB)
                   and item["right_subject_key"] not in (keyedA, keyedB)
                   for item in resultDefault["items"])
