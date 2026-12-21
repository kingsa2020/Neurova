# -*- coding: utf-8 -*-
"""UO-6：逐结果反馈 + 组合权威度信号接既有采纳先验。

契约：
- 权威度 = evidence_state / confidence / source_profile / 采纳三态的组合，单一权重表
  （feedback_prior.py）：evidence 非 evidenced 不给正加成（failed 低权、unevidenced
  封顶 1.0），confidence 仅在 evidenced 时计入，injected_count 只作统计不参与排序；
- 排序结果带 per-result `rank` / `rank_reason` / `authority_prior`，旧字段
  `base_score` / `adoption_prior` / `adoption_outcome` 保持兼容；
- 冲突裁决把权威度作为最后一级信号（证据门之后），权威度差不足阈值仍留人工；
- 逐结果反馈写面（POST /api/v1/knowledge/feedback）接受 results / citations /
  feedback / outcome / corrected_answer：fact → recordAdoption、item →
  recordEntryAdoption（不造第二套存储），读取权限沿用读面单源，不可见/越权目标
  不落库且不泄露存在性；term 无采纳三态，如实 skipped。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.api.endpoints import knowledge as knowledge_module
from neurova.knowledge.feedback_prior import (
    authorityPrior,
    authoritySignal,
    outcomeFromFeedback,
    rerankByAdoption,
)
from neurova.knowledge.foundation.conflict_judge import KnowledgeConflictJudge
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.source_profile import SourceProfile
from neurova.knowledge.repository import KnowledgeRepository

PREFIX = "/v1/knowledge"
ALICE = {"user_id": "u1", "username": "alice", "role": "user",
         "neuser_id": "u1", "tenant_id": "default"}
UNRESTRICTED = {"tenant_id": "default", "group_id": None, "allowed_categories": [],
                "restricted": False, "default_category": None}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "neurova.auth.user_group_model.resolveUserDepartment",
        lambda username, **kw: dict(UNRESTRICTED),
    )
    store = KnowledgeFactStore(str(tmp_path / "facts.db"))
    repo = KnowledgeRepository(str(tmp_path / "kb"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.knowledge_facts.get_knowledge_fact_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "neurova.knowledge.repository.get_knowledge_repository",
        lambda: repo,
    )
    monkeypatch.setattr(
        "neurova.api.agent_access.agentOwnerById",
        lambda agent_id: "u1" if str(agent_id) == "default" else None,
    )
    app = FastAPI()
    app.include_router(knowledge_module.router, prefix=PREFIX)
    holder = {"user": dict(ALICE)}
    app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
        lambda: holder["user"]
    yield {"store": store, "repo": repo, "client": TestClient(app), "holder": holder}
    store.close()


def _seedFact(store, *, tenant="default", agent="default", content="订单已支付"):
    key = store.upsertSubject(agent, "客户-" + tenant, tenantId=tenant)
    return store.upsertFact(agent, key, "status", "paid", content,
                            tenantId=tenant, category="finance")


def _seedItem(repo, *, owner="u1", title="文档", content="正文内容", visibility="private"):
    return repo.create_knowledge(
        "a1", title=title, content=content, category="finance",
        owner_user_id=owner, tenant_id="default", visibility=visibility,
    )["knowledge_id"]


class TestAuthoritySignal:
    def testOutcomeFromFeedbackIsSingleSource(self):
        assert outcomeFromFeedback(None) is None
        assert outcomeFromFeedback("like") == "success"
        assert outcomeFromFeedback("dislike") == "failure"
        assert outcomeFromFeedback("like", "正确答案") == "failure"
        assert outcomeFromFeedback(None, "修正") == "failure"
        assert outcomeFromFeedback("like", None, explicitOutcome="unevidenced") == "unevidenced"
        assert outcomeFromFeedback(None, None, explicitOutcome="failure") == "failure"

    def testLegacyAdoptionOnlyItemsKeepWeightsAndGainRankReason(self):
        rows = rerankByAdoption([
            {"id": "ok", "score": 0.80, "adoption_outcome": "success"},
            {"id": "bad", "score": 0.90, "adoption_outcome": "failure"},
            {"id": "doc", "score": 0.85},
        ])
        assert [row["id"] for row in rows] == ["ok", "doc", "bad"]
        assert rows[0]["base_score"] == 0.80
        assert rows[0]["adoption_prior"] == 1.10
        assert rows[0]["authority_prior"] == 1.10
        assert [row["rank"] for row in rows] == [1, 2, 3]
        assert "adoption" in rows[0]["rank_reason"]
        assert rows[2]["adoption_prior"] == 0.60

    def testAuthorityCombinesEvidenceConfidenceTrustAndEvidenceGateWins(self):
        unevidenced = {"id": "u", "score": 0.90, "adoption_outcome": "success",
                       "evidence_state": "unevidenced", "confidence": 0.95}
        evidenced = {"id": "e", "score": 0.88, "evidence_state": "evidenced",
                     "confidence": 0.80, "source_profile": {"trust": 0.9}}
        assert authorityPrior(unevidenced) <= 1.0, "无据项不得靠采纳/置信越过 1.0"
        assert authorityPrior(evidenced) > 1.0
        rows = rerankByAdoption([unevidenced, evidenced])
        assert [row["id"] for row in rows] == ["e", "u"], "证据门优先于基础分与采纳"
        assert "evidence" in rows[0]["rank_reason"]
        assert "confidence" in rows[0]["rank_reason"]
        assert "source" in rows[0]["rank_reason"] or "trust" in rows[0]["rank_reason"]

        failed = {"score": 0.90, "adoption_outcome": "success",
                  "evidence_state": "failed", "confidence": 0.99}
        assert authorityPrior(failed) <= 0.75, "failed 证据态封顶，采纳不得抬回"

        sig = authoritySignal(evidenced)
        assert sig["prior"] == pytest.approx(authorityPrior(evidenced), rel=1e-6)
        assert "evidence_state" in sig["components"]
        assert sig["reasons"]

    def testConfidenceOnlyCountsWhenEvidenced(self):
        plain = {"score": 0.8, "confidence": 0.99}
        assert authorityPrior(plain) == 1.0
        low = authorityPrior({"score": 0.8, "confidence": 0.1, "evidence_state": "evidenced"})
        high = authorityPrior({"score": 0.8, "confidence": 0.9, "evidence_state": "evidenced"})
        assert high > low

    def testSourceTrustAcceptsQualifierProfileShape(self):
        low = authorityPrior({
            "score": 0.8, "evidence_state": "evidenced",
            "qualifier": {"_source_profile": {"trust": 0.1}},
        })
        high = authorityPrior({
            "score": 0.8, "evidence_state": "evidenced",
            "qualifier": {"_source_profile": {"trust": 0.9}},
        })
        assert high > low

    def testInjectedCountIsStatsNotRankSignal(self):
        assert authorityPrior({"score": 0.8, "injected_count": 99}) == \
            authorityPrior({"score": 0.8, "injected_count": 0})


class TestPerResultFeedbackApi:
    def testLikeRecordsFactAndItemOutcome(self, env):
        store, repo, client = env["store"], env["repo"], env["client"]
        fid = _seedFact(store)
        kid = _seedItem(repo)
        resp = client.post(PREFIX + "/feedback", json={
            "feedback": "like",
            "results": [{"layer": "fact", "id": fid}, {"layer": "item", "id": kid}],
        })
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["recorded"] == 2
        assert store.fact(fid)["adoption_outcome"] == "success"
        assert repo.get_item("a1", kid)["adoption_outcome"] == "success"

        resp = client.post(PREFIX + "/feedback", json={
            "outcome": "failure",
            "results": [{"layer": "fact", "id": fid}],
        })
        assert resp.status_code == 200, resp.text
        assert store.fact(fid)["adoption_outcome"] == "failure"

    def testCitationsInferredAndCorrectedAnswerForcesFailure(self, env):
        store, repo, client = env["store"], env["repo"], env["client"]
        fid = _seedFact(store)
        kid = _seedItem(repo)
        resp = client.post(PREFIX + "/feedback", json={
            "feedback": "like",
            "corrected_answer": "正确答案应是已退款",
            "citations": [fid, kid],
        })
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["recorded"] == 2
        assert store.fact(fid)["adoption_outcome"] == "failure"
        assert repo.get_item("a1", kid)["adoption_outcome"] == "failure"

    def testPerResultOutcomeOverridesTopLevel(self, env):
        store, client = env["store"], env["client"]
        fid = _seedFact(store)
        resp = client.post(PREFIX + "/feedback", json={
            "outcome": "success",
            "results": [{"layer": "fact", "id": fid, "outcome": "failure",
                         "rank": 2, "reason": "答非所问"}],
        })
        assert resp.status_code == 200, resp.text
        assert store.fact(fid)["adoption_outcome"] == "failure"

    def testInvisibleOrUnknownTargetsAreRejectedWithoutWrites(self, env):
        store, repo, client = env["store"], env["repo"], env["client"]
        bobKid = _seedItem(repo, owner="u2", title="Bob 私有")
        otherFact = _seedFact(store, tenant="other", content="别的租户事实")
        resp = client.post(PREFIX + "/feedback", json={
            "outcome": "success",
            "results": [
                {"layer": "item", "id": bobKid},
                {"layer": "fact", "id": otherFact},
                {"layer": "term", "id": "OrderStatus"},
                {"layer": "fact", "id": "ghost-fact-id"},
            ],
        })
        assert resp.status_code == 200, resp.text
        rows = resp.json()["data"]["results"]
        assert all(row["recorded"] is False for row in rows)
        assert repo.get_item("a1", bobKid)["adoption_outcome"] is None
        assert store.fact(otherFact)["adoption_outcome"] is None
        assert any("unsupported" in str(row.get("error") or "") for row in rows)
        assert all(
            str(row.get("error") or "") in ("not_found_or_forbidden", "unsupported_layer")
            for row in rows
        )

    def testMissingOutcomeOrEmptyTargetsRejected400(self, env):
        store, client = env["store"], env["client"]
        fid = _seedFact(store)
        resp = client.post(PREFIX + "/feedback", json={
            "results": [{"layer": "fact", "id": fid}],
        })
        assert resp.status_code == 400, resp.text
        resp = client.post(PREFIX + "/feedback", json={"feedback": "like"})
        assert resp.status_code == 400, resp.text


class TestConflictAuthorityTieBreak:
    def _tieFacts(self, store, subject):
        key = store.upsertSubject("default", subject)
        first = store.upsertFact("default", key, "version", "1.0", "旧说法",
                                 recordedAt="2026-05-01T00:00:00+00:00")
        second = store.upsertFact("default", key, "version", "2.0", "新说法",
                                  recordedAt="2026-05-01T00:00:00+00:00")
        for fid in (first, second):
            store.setEvidenceState(fid, "evidenced")
            store.setConfidence(fid, 0.6)
        return first, second

    def testAuthorityBreaksTieAfterEvidenceGate(self, env):
        store = env["store"]
        old, new = self._tieFacts(store, "神经瓦")
        store.recordAdoption(old, "failure")
        store.recordAdoption(new, "success")
        judge = KnowledgeConflictJudge(store)
        conflicts = judge.record(subjectLabel="神经瓦", predicateTermId="version")
        assert conflicts[0]["status"] == "auto_resolved"
        assert conflicts[0]["recommended_policy"] == "credibility_weighted"
        assert "权威度" in conflicts[0]["policy_basis"]
        assert store.fact(new)["status"] == "active"
        assert store.fact(old)["status"] == "superseded"

    def testUnevidencedMemberStillBlocksAuthority(self, env):
        store = env["store"]
        key = store.upsertSubject("default", "无据主题")
        good = store.upsertFact("default", key, "version", "1.0", "旧说法",
                                recordedAt="2026-05-01T00:00:00+00:00")
        blind = store.upsertFact("default", key, "version", "2.0", "新说法",
                                 recordedAt="2026-05-01T00:00:00+00:00")
        store.setEvidenceState(good, "evidenced")
        store.setConfidence(good, 0.6)
        store.setEvidenceState(blind, "unevidenced")
        store.recordAdoption(good, "success")
        store.recordAdoption(blind, "failure")
        conflict = KnowledgeConflictJudge(store).record(
            subjectLabel="无据主题", predicateTermId="version")[0]
        assert conflict["status"] == "pending"
        assert conflict["recommended_policy"] == "manual"
        assert "unevidenced" in conflict["policy_basis"]

    def testNearTieTrustStillManualViaAuthorityMargin(self, env):
        store = env["store"]
        first, second = self._tieFacts(store, "近平局主题")
        judge = KnowledgeConflictJudge(store)
        conflicts = judge.record(
            subjectLabel="近平局主题", predicateTermId="version",
            profiles={
                first: SourceProfile(sourceType="crm", trust=0.51),
                second: SourceProfile(sourceType="erp", trust=0.50),
            },
        )
        assert conflicts[0]["status"] == "pending"
        assert conflicts[0]["recommended_policy"] == "manual"
