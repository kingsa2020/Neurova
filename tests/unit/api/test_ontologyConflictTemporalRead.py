# -*- coding: utf-8 -*-
"""本体只读接线面：冲突消解建议（U6）与 Allen 时间关系（U4）。

两条都是既有纯函数/只读建议面的 **REST 消费口**——此前只有测试引用，
生产零导入（12-07/12-08 审计「5 个 ontology 模块待接线」）。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.api.endpoints import knowledge as knowledge_module
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

USER = {"user_id": "1", "username": "alice", "role": "user", "neuser_id": "1"}
PREFIX = "/v1/knowledge"


@pytest.fixture()
def api(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "facts.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store)
    registry = OntologyTermRegistry(store)
    registry.register("Order", "concept", label="订单")
    registry.register("hasRiskLevel", "relation", label="有风险等级",
                      domain=["Order"])
    app = FastAPI()
    app.include_router(knowledge_module.router, prefix=PREFIX)
    app.dependency_overrides[
        knowledge_auth.get_current_user_or_service] = lambda: USER
    yield store, TestClient(app)
    store.close()


def _addFact(store, subjectKey, value, *, confidence=None, recordedAt=None,
             validFrom=None, validUntil=None):
    return store.upsertFact(
        agentId="default", subjectKey=subjectKey, predicateTermId="hasRiskLevel",
        objectTerm=value, content="%s hasRiskLevel %s" % (subjectKey, value),
        confidence=confidence, recordedAt=recordedAt,
        validFrom=validFrom, validUntil=validUntil)


class TestConflictAdviceEndpoint:
    def test_returnsHighestConfidenceAdvice(self, api):
        store, client = api
        key = store.upsertSubject("default", "订单D01")
        _addFact(store, key, "高", confidence=0.9,
                 recordedAt="2026-11-01T10:00:00+00:00")
        _addFact(store, key, "低", confidence=0.4,
                 recordedAt="2026-11-02T10:00:00+00:00")

        resp = client.get(PREFIX + "/ontology/conflict-advice",
                          params={"subject_key": key,
                                  "predicate_term_id": "hasRiskLevel"})
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["strategy"] == "highest_confidence"
        assert data["suggestedValue"] == "高"
        assert len(data["candidates"]) == 2
        # highest_confidence 的 evidence 是胜出事实（其余候选在 candidates 里）。
        assert len(data["evidence"]) == 1

    def test_noConflictIsHonestNoneStrategy(self, api):
        store, client = api
        key = store.upsertSubject("default", "订单D02")
        _addFact(store, key, "中", confidence=0.5)

        data = client.get(PREFIX + "/ontology/conflict-advice",
                          params={"subject_key": key,
                                  "predicate_term_id": "hasRiskLevel"}).json()["data"]
        assert data["strategy"] == "none"
        assert data["suggestedValue"] == "中"

    def test_invalidStrategyRejected(self, api):
        _store, client = api
        resp = client.get(PREFIX + "/ontology/conflict-advice",
                          params={"subject_key": "任意",
                                  "predicate_term_id": "hasRiskLevel",
                                  "strategy": "bogus"})
        assert resp.status_code == 400, resp.text


class TestTemporalRelationsEndpoint:
    def test_pairwiseAllenRelationFromFactWindows(self, api):
        store, client = api
        key = store.upsertSubject("default", "项目T01")
        earlier = _addFact(store, key, "一期",
                           validFrom="2026-01-01T00:00:00+00:00",
                           validUntil="2026-01-31T00:00:00+00:00")
        later = _addFact(store, key, "二期",
                         validFrom="2026-02-01T00:00:00+00:00",
                         validUntil="2026-02-28T00:00:00+00:00")

        resp = client.get(PREFIX + "/ontology/temporal-relations",
                          params={"fact_ids": f"{earlier},{later}"})
        assert resp.status_code == 200, resp.text
        relations = resp.json()["data"]["relations"]
        assert relations == [{"aId": earlier, "bId": later, "relation": "before"}]

    def test_missingWindowsProduceNoRelation(self, api):
        store, client = api
        key = store.upsertSubject("default", "项目T02")
        first = _addFact(store, key, "无窗口")
        second = _addFact(store, key, "也无窗口",
                          validFrom="2026-01-01T00:00:00+00:00",
                          validUntil="2026-01-02T00:00:00+00:00")

        data = client.get(PREFIX + "/ontology/temporal-relations",
                          params={"fact_ids": f"{first},{second}"}).json()["data"]
        assert data["relations"] == []
        assert len(data["facts"]) == 2

    def test_needsAtLeastTwoFactIds(self, api):
        _store, client = api
        resp = client.get(PREFIX + "/ontology/temporal-relations",
                          params={"fact_ids": "only-one"})
        assert resp.status_code == 422, resp.text


class TestRecommendationFromFeedbackEndpoint:
    def test_extractedPreferencesDriveProductRecommendation(self, api):
        _store, client = api
        body = {
            "customer_id": "c1",
            "feedback_text": "海鲜过敏，预算有限，便宜点好",
            "products": [
                {"product_id": "p1", "attributes": {"has_seafood": "true", "price": "500"}},
                {"product_id": "p2", "attributes": {"has_seafood": "false", "price": "200"}},
            ],
        }
        resp = client.post(PREFIX + "/ontology/recommend", json=body)
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        attrs = {p["attribute"] for p in data["preferences"]}
        assert {"has_seafood", "price"} <= attrs, data["preferences"]
        assert [r["productId"] for r in data["recommendations"]] == ["p2"]
        assert data["recommendations"][0]["rank"] == 1

    def test_emptyFeedbackReturnsNoPreferencesHonestly(self, api):
        _store, client = api
        data = client.post(PREFIX + "/ontology/recommend", json={
            "feedback_text": "",
            "products": [{"product_id": "p1", "attributes": {}}],
        }).json()["data"]
        assert data["preferences"] == []
        assert [r["productId"] for r in data["recommendations"]] == ["p1"]
