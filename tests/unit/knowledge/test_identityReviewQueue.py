# -*- coding: utf-8 -*-
"""OC-2：事实侧低置信身份人工评审队列（knowledge_identity_reviews）。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.admission import productionAdmissionGate
from neurova.knowledge.foundation.admission import AdmissionRequest
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    registry = OntologyTermRegistry(s)
    registry.registerMany([{"termId": "hasStatus", "kind": "relation"}])
    yield s
    s.close()


def _admit(store, subject, value="open", tenant="default"):
    content = "%s hasStatus %s" % (subject, value)
    return productionAdmissionGate(store, toolVersion="oc2").admit(AdmissionRequest(
        agentId="default", tenantId=tenant, subjectLabel=subject,
        predicateTermId="hasStatus", objectTerm=value, content=content,
        assertions=[{"actorType": "pipeline", "actorId": "unit", "mediumRef": "unit:test",
                     "statementText": content}],
    ))


def _makeReview(store):
    first = _admit(store, "Order Alpha", "open")
    second = _admit(store, "Order Alpah", "paused")
    assert second.needsHumanReview is True
    reviews = store.listIdentityReviews(
        status="pending", agentId="default", tenantId="default")
    assert len(reviews) == 1
    return first, second, reviews[0]


class TestReviewQueue:
    def test_reviewBandAdmissionEnqueuesReview(self, store):
        first, second, review = _makeReview(store)
        assert {review["left_subject_key"], review["right_subject_key"]} == {
            first.subjectKey, second.subjectKey}
        assert abs(float(review["similarity"]) - 0.9) < 0.05
        assert review["status"] == "pending"
        assert review["origin"] == "admission"
        assert review["left_label"] and review["right_label"]

    def test_highConfidenceAutoMergeDoesNotEnqueue(self, store):
        first = _admit(store, "CustomerA", "open")
        second = _admit(store, "CustomerB", "paused")
        assert second.subjectKey == first.subjectKey, ">=0.92 自动合并，不新建主体"
        assert store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default") == []

    def test_resolveMergedMovesFactsAndAudits(self, store):
        first, second, review = _makeReview(store)
        result = store.resolveIdentityReview(
            review["review_id"], "merged", decidedBy="admin",
            reason="同一订单", tenantId="default")
        assert result["status"] == "resolved"
        assert result["decision"] == "merged"
        assert result["decided_by"] == "admin" and result["reason"] == "同一订单"
        # 更早创建的主体保留为规范根（Order Alpha → first）
        target = first.subjectKey
        merged = store.subjectFor(second.subjectKey) or {}
        assert merged.get("merged_into") == target
        assert store.subjectFor(target)["status"] == "active"
        objects = {f["object_term"] for f in store.factsForSubject(target)}
        assert objects == {"open", "paused"}
        assert store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default") == []

    def test_mergedRequiresReason(self, store):
        _first, _second, review = _makeReview(store)
        with pytest.raises(ValueError, match="理由"):
            store.resolveIdentityReview(
                review["review_id"], "merged", decidedBy="admin", reason="",
                tenantId="default")
        assert len(store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default")) == 1

    def test_resolveKeptNoRepeatProposal(self, store):
        first, second, review = _makeReview(store)
        result = store.resolveIdentityReview(
            review["review_id"], "kept", decidedBy="admin", reason="不同订单",
            tenantId="default")
        assert result["decision"] == "kept" and result["status"] == "resolved"
        # 同 pair 再次入队被拒绝（保持分开的裁决去重）
        again = store.enqueueIdentityReview(
            "default", first.subjectKey, second.subjectKey, 0.9,
            tenantId="default")
        assert again is None
        assert store.listIdentityReviews(
            status="pending", agentId="default", tenantId="default") == []
        with pytest.raises(LookupError):
            store.resolveIdentityReview(
                review["review_id"], "kept", decidedBy="admin", reason="x",
                tenantId="default")

    def test_crossTenantIsolation(self, store):
        _first, _second, review = _makeReview(store)
        assert store.listIdentityReviews(
            status="pending", agentId="default", tenantId="tenant-b") == []
        with pytest.raises(LookupError):
            store.resolveIdentityReview(
                review["review_id"], "kept", decidedBy="admin", reason="x",
                tenantId="tenant-b")

    def test_invalidDecisionRejected(self, store):
        _first, _second, review = _makeReview(store)
        with pytest.raises(ValueError, match="decision"):
            store.resolveIdentityReview(
                review["review_id"], "maybe", decidedBy="admin", reason="x",
                tenantId="default")
