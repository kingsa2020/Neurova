# -*- coding: utf-8 -*-
"""AJ-1（主文档 §5.1，P1）：候选门禁接外部任务判据（配对评估臂）。

判据（先红后绿）：
- `checkGate` 默认 `fitnessMode="off"` 行为/回执形状零变化（不调用 evaluator）；
- `shadow` 只记录 fitness 回执（逐 CQ baseline/draft delta、summary、verdict、
  evaluationSet），不改门禁判定；
- `enforce` 下候选导致 fitness 退化即 fail（原因点名 fitness），提升/不变 pass；
- 默认评估器接 O1 CQ 正确率 oracle（`evaluateCqAccuracy`），只跑选定 CQ 子集；
- 端点 `/ontology/check-gate` 支持 `fitness_mode` / `fitness_cq_ids` / `agent_id`
  并回传 fitness 回执；非法 mode 拒绝。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.pipeline import checkGate
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

ADMIN = {"user_id": "9", "username": "admin", "role": "admin", "tenant_id": "default"}
PREFIX = "/v1/knowledge"


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = KnowledgeFactStore(str(tmp_path / "kb.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s
    )
    yield s
    s.close()


def _seedTransitiveChain(store):
    """登记传递关系 knows + 种子规则 + 甲→乙→丙 facts（让 CQ-03 有 measured 读数）。"""
    registry = OntologyTermRegistry(store)
    registry.register("knows", "relation", label="认识", transitive=True)
    ForwardChainingEngine(store).ensureAutoRules(tenantId="default")
    s_a = store.upsertSubject("default", "甲")
    s_b = store.upsertSubject("default", "乙")
    store.upsertSubject("default", "丙")
    store.upsertFact("default", s_a, "knows", "乙", "甲 knows 乙")
    store.upsertFact("default", s_b, "knows", "丙", "乙 knows 丙")


class TestGateFitnessModes:
    def testOffByDefaultDoesNotCallEvaluatorOrAddFitness(self, store):
        calls = {"n": 0}

        def _evaluator(armStore, armEngine, agentId, tenantId):
            calls["n"] += 1
            return {"CQ-03": 0.5}

        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "cand_off", "kind": "concept"}],
                        fitnessEvaluator=_evaluator)
        assert out["gate"] == "pass"
        assert "fitness" not in out, "默认 off 不得改变回执形状"
        assert calls["n"] == 0, "默认 off 不调用 evaluator"

    def testShadowModeRecordsFitnessRegressWithoutChangingVerdict(self, store):
        def _evaluator(armStore, armEngine, agentId, tenantId):
            # baseline 传入的就是原 store；draft 是克隆副本
            return {"CQ-03": 1.0 if armStore is store else 0.5}

        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "cand_shadow", "kind": "concept"}],
                        fitnessMode="shadow", fitnessEvaluator=_evaluator)

        assert out["gate"] == "pass", "shadow 只记账不改判定"
        fitness = out["fitness"]
        assert fitness["mode"] == "shadow"
        assert fitness["enforced"] is False
        assert fitness["verdict"] == "regress"
        assert fitness["summary"]["regressed"] == 1
        assert fitness["summary"]["compared"] == 1
        item = next(i for i in fitness["items"] if i["cqId"] == "CQ-03")
        assert item["baselineAccuracy"] == 1.0
        assert item["draftAccuracy"] == 0.5
        assert item["delta"] == -0.5
        assert item["status"] == "regressed"

    def testEnforceModeFailsWhenFitnessRegresses(self, store):
        def _evaluator(armStore, armEngine, agentId, tenantId):
            return {"CQ-03": 1.0 if armStore is store else 0.5}

        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "cand_enforce", "kind": "concept"}],
                        fitnessMode="enforce", fitnessEvaluator=_evaluator)

        assert out["gate"] == "fail"
        assert out["fitness"]["enforced"] is True
        assert out["fitness"]["verdict"] == "regress"
        assert any("fitness" in reason for reason in out["reasons"]), out["reasons"]

    def testEnforceModePassesWhenFitnessImprovesOrUnchanged(self, store):
        def _evaluator(armStore, armEngine, agentId, tenantId):
            return {"CQ-03": 0.5 if armStore is store else 1.0}

        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "cand_ok", "kind": "concept"}],
                        fitnessMode="enforce", fitnessEvaluator=_evaluator)
        assert out["gate"] == "pass"
        assert out["fitness"]["verdict"] == "pass"
        assert out["fitness"]["summary"]["improved"] == 1
        assert out["fitness"]["summary"]["regressed"] == 0

    def testInvalidFitnessModeRejected(self, store):
        with pytest.raises(ValueError, match="fitnessMode"):
            checkGate(store, "default", "default", fitnessMode="wrong")

    def testPlainMappingEvaluatorAccepted(self, store):
        """注入 evaluator 可直接返回 {metric: score} 映射（无需 scores 信封）。"""
        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "cand_map", "kind": "concept"}],
                        fitnessMode="shadow",
                        fitnessEvaluator=lambda s, e, a, t: {"CQ-03": 1.0})
        assert out["fitness"]["baseline"]["CQ-03"] == 1.0
        assert out["fitness"]["draft"]["CQ-03"] == 1.0
        assert out["fitness"]["verdict"] == "pass"
        assert out["fitness"]["evaluationSet"] == ["CQ-03"]


class TestDefaultCqFitnessEvaluator:
    def testDefaultEvaluatorUsesCqOracleSubset(self, store):
        _seedTransitiveChain(store)
        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "cand_cq", "kind": "concept"}],
                        fitnessMode="shadow", fitnessCqIds=["CQ-03"])

        fitness = out["fitness"]
        assert fitness["evaluator"] == "cq-accuracy-oracle-v1"
        assert fitness["evaluationSet"] == ["CQ-03"]
        assert fitness["evaluationSetId"] == "custom-cq-subset"
        assert fitness["baseline"]["CQ-03"] == 1.0
        assert fitness["draft"]["CQ-03"] == 1.0
        item = next(i for i in fitness["items"] if i["cqId"] == "CQ-03")
        assert item["delta"] == 0.0 and item["status"] == "unchanged"

    def testDefaultEvaluationSetIsFixedRuleOracleSubset(self, store):
        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "cand_default_set", "kind": "concept"}],
                        fitnessMode="shadow")
        fitness = out["fitness"]
        assert fitness["evaluationSetId"] == "rule-cq-oracle-v1"
        assert fitness["evaluationSet"] == ["CQ-01", "CQ-02", "CQ-03", "CQ-05", "CQ-10"]
        assert set(fitness["baseline"]) == set(fitness["evaluationSet"])


class TestCqAccuracyCqFilter:
    def testEvaluateCqAccuracyHonorsCqIdsSubset(self, store):
        from neurova.benchmark.cq_accuracy import evaluateCqAccuracy

        _seedTransitiveChain(store)
        engine = ForwardChainingEngine(store)
        reports = evaluateCqAccuracy(
            store, engine, agentId="default", tenantId="default",
            predicate="knows", cqIds=["CQ-03"])
        assert [r["cqId"] for r in reports] == ["CQ-03"]
        assert reports[0]["accuracyState"] == "measured"
        assert reports[0]["accuracy"] == 1.0


class TestCheckGateFitnessEndpoint:
    @pytest.fixture
    def client(self, store):
        from neurova.api.endpoints import knowledge_schema_suggester

        app = FastAPI()
        app.include_router(knowledge_schema_suggester.router, prefix=PREFIX)
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = (
            lambda: dict(ADMIN)
        )
        return TestClient(app)

    def testEndpointForwardsFitnessModeAgentAndReturnsReceipt(self, client, store):
        _seedTransitiveChain(store)
        resp = client.post(PREFIX + "/ontology/check-gate", json={
            "agent_id": "default",
            "term_upserts": [{"termId": "cand_e2e", "kind": "concept"}],
            "fitness_mode": "shadow",
            "fitness_cq_ids": ["CQ-03"],
        })
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["gate"] == "pass"
        assert data["fitness"]["mode"] == "shadow"
        assert data["fitness"]["evaluationSet"] == ["CQ-03"]
        assert data["fitness"]["baseline"]["CQ-03"] == 1.0

    def testEndpointRejectsInvalidFitnessMode(self, client):
        resp = client.post(PREFIX + "/ontology/check-gate", json={
            "fitness_mode": "sometimes",
        })
        assert resp.status_code in (400, 422), resp.text
