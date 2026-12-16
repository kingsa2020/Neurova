# -*- coding: utf-8 -*-
"""AJ-4（主文档 §5.4，P2）：CQ 驱动 TBox 片段扩展通道（零新索引词面检索版）。

判据（先红后绿）：
- 词面检索：按 CQ 问题从术语/规则/形状构建最小相关片段，租户隔离、limit 生效；
- LLM 候选生成：严格 JSON（注入 llmCall），失败/异常/空候选显式状态且不造建议；
- 候选入既有 schema_suggestions 审批流（kind=cq_term|cq_rule，source_id=cq-extension），
  幂等去重；批准走 `pipeline.run`（dry-run/基线），证据锚点含 `cq:<id>`；
- 特征开关默认 off（D-28），端点默认 403、开启后返回片段/候选回执；
- 模型可见 prompt 文本先 case 后修（EvalCase 红→绿自证）。
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.schema_suggester import SchemaSuggester
from neurova.knowledge.ontology.shapes import ShapeRegistry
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


def _seedTBox(store):
    r1 = OntologyTermRegistry(store)
    r1.register("order", "concept", label="订单", definition="交易订单")
    r1.register("high_risk_order", "concept", label="高风险订单",
                parentTermId="order", definition="需人工复核的订单")
    r1.register("located_in", "relation", label="位于", domain=["order"])
    # 另一租户同名线索术语：检索不得跨租户泄漏
    other = OntologyTermRegistry(store)
    other.register("secret_order", "concept", label="机密订单", tenantId="tenant_b")
    ForwardChainingEngine(store).registerRule(
        "order_risk_rule", "network_device",
        [{"atom": "is_a", "subject": "X", "object": "Y"}], tenantId="default")
    ShapeRegistry(store).register(
        "default", "order_shape", "relation", "in", {"values": ["x"]},
        targetTermId="located_in")


class TestFragmentRetrieval:
    def testLexicalRetrievalMinimalAndTenantScoped(self, store):
        from neurova.knowledge.ontology.cq_extension import retrieveOntologyFragment

        _seedTBox(store)
        out = retrieveOntologyFragment(
            store, "default", "哪些订单当前被归为高风险订单？", limit=4)
        assert out["question"]
        assert out["tokens"]
        assert 1 <= len(out["elements"]) <= 4
        ids = {el["elementId"] for el in out["elements"]}
        assert "high_risk_order" in ids, out["elements"]
        assert "order" in ids
        assert "secret_order" not in ids, "租户隔离：不得检索到 tenant_b 的术语"
        for el in out["elements"]:
            assert {"elementType", "elementId", "text", "score"} <= set(el)
        # 结果按相关性降序、稳定排序
        scores = [el["score"] for el in out["elements"]]
        assert scores == sorted(scores, reverse=True)

        otherOut = retrieveOntologyFragment(
            store, "tenant_b", "哪些订单当前被归为高风险订单？", limit=10)
        otherIds = {el["elementId"] for el in otherOut["elements"]}
        assert "secret_order" in otherIds
        assert "high_risk_order" not in otherIds

    def testRetrievalIncludesRulesAndShapes(self, store):
        from neurova.knowledge.ontology.cq_extension import retrieveOntologyFragment

        _seedTBox(store)
        out = retrieveOntologyFragment(
            store, "default", "order_risk_rule located_in", limit=10)
        types = {el["elementType"] for el in out["elements"]}
        assert "rule" in types and "shape" in types, out["elements"]


class TestProposalGeneration:
    def testProposeRecordsCandidatesWithCqEvidenceAnchor(self, store):
        from neurova.knowledge.ontology.cq_extension import proposeOntologyExtension

        _seedTBox(store)
        calls = {"n": 0}

        def _llm(prompt: str) -> str:
            calls["n"] += 1
            assert "CQ-03" in prompt or "传递" in prompt
            return json.dumps({"candidates": [{
                "type": "term", "termId": "reachable_entity", "kind": "concept",
                "label": "可达实体", "definition": "从起点沿传递关系可达的实体",
                "parentTermId": "order", "rationale": "CQ-03 需要可达实体概念",
            }]}, ensure_ascii=False)

        out = proposeOntologyExtension(
            store, "default", cqId="CQ-03", llmCall=_llm)
        assert out["status"] == "ok", out
        assert calls["n"] == 1
        assert len(out["recorded"]) == 1
        assert out["candidates"][0]["type"] == "term"
        assert out["candidates"][0]["evidenceRefs"] == ["cq:CQ-03"]
        assert "fragment" in out and "elements" in out["fragment"]

        rows = SchemaSuggester(store).listSuggestions("default", status="pending")
        assert len(rows) == 1
        assert rows[0]["kind"] == "cq_term"
        assert rows[0]["source_id"] == "cq-extension"
        assert rows[0]["payload"]["rationale"] == "CQ-03 需要可达实体概念"
        assert rows[0]["payload"]["evidenceRefs"] == ["cq:CQ-03"]

    def testProposeRequiresQuestionOrCqIdAndResolvesUnknown(self, store):
        from neurova.knowledge.ontology.cq_extension import proposeOntologyExtension

        with pytest.raises(ValueError, match="cqId"):
            proposeOntologyExtension(store, "default", llmCall=lambda p: "{}")
        with pytest.raises(LookupError):
            proposeOntologyExtension(store, "default", cqId="CQ-999",
                                     llmCall=lambda p: "{}")

    def testStrictJsonFailureDoesNotFabricateSuggestions(self, store):
        from neurova.knowledge.ontology.cq_extension import proposeOntologyExtension

        out = proposeOntologyExtension(
            store, "default", cqId="CQ-03", llmCall=lambda p: "not-json")
        assert out["status"] == "llm_invalid"
        assert out["recorded"] == []
        assert SchemaSuggester(store).listSuggestions("default") == []

        out2 = proposeOntologyExtension(
            store, "default", cqId="CQ-03",
            llmCall=lambda p: json.dumps({"candidates": []}))
        assert out2["status"] == "no_candidates"
        assert out2["recorded"] == []

        def _raise(_prompt):
            raise RuntimeError("模型不可用")

        out3 = proposeOntologyExtension(store, "default", cqId="CQ-03", llmCall=_raise)
        assert out3["status"] == "llm_error"
        assert "模型不可用" in out3["error"]
        assert SchemaSuggester(store).listSuggestions("default") == []

        out4 = proposeOntologyExtension(store, "default", cqId="CQ-03", llmCall=None)
        assert out4["status"] == "llm_unavailable"
        assert out4["recorded"] == []

    def testProposeIsIdempotentAcrossRuns(self, store):
        from neurova.knowledge.ontology.cq_extension import proposeOntologyExtension

        payload = json.dumps({"candidates": [{
            "type": "term", "termId": "order_ev", "kind": "concept",
            "label": "订单证据", "rationale": "理由",
        }]})
        first = proposeOntologyExtension(
            store, "default", cqId="CQ-03", llmCall=lambda p: payload)
        second = proposeOntologyExtension(
            store, "default", cqId="CQ-03", llmCall=lambda p: payload)
        assert len(first["recorded"]) == 1
        assert second["recorded"] == []
        assert len(second["skipped"]) == 1
        assert len(SchemaSuggester(store).listSuggestions("default")) == 1


class TestCqCandidateApproval:
    def testApproveTermAndRuleThroughPipeline(self, store):
        from neurova.knowledge.ontology.cq_extension import proposeOntologyExtension

        _seedTBox(store)

        def _llm(_prompt):
            return json.dumps({"candidates": [
                {"type": "term", "termId": "risk_order_v2", "kind": "concept",
                 "label": "高风险订单V2", "parentTermId": "order",
                 "rationale": "CQ-03 证据理由"},
                {"type": "rule", "ruleId": "risk_rule_v2",
                 "headPredicate": "network_device",
                 "body": [{"atom": "is_a", "subject": "X", "object": "Y"}],
                 "rationale": "规则依据"},
            ]}, ensure_ascii=False)

        out = proposeOntologyExtension(store, "default", cqId="CQ-03", llmCall=_llm)
        assert out["status"] == "ok"
        suggester = SchemaSuggester(store)
        rows = {row["kind"]: row for row in suggester.listSuggestions("default")}
        assert set(rows) == {"cq_term", "cq_rule"}

        termRow = rows["cq_term"]
        termResult = suggester.decideSuggestion(
            "default", termRow["suggestion_id"], "approved", reviewedBy="alice",
            evidenceHash=termRow["evidence_hash"], evidenceMode="enforce")
        assert termResult["status"] == "approved"
        assert termResult["evidence"]["verdict"] == "pass"
        registry = OntologyTermRegistry(store)
        assert registry.term("risk_order_v2") is not None
        assert store.listBaselines(scope="ontology_pipeline"), "批准必须走 pipeline.run 冻结基线"

        ruleRow = rows["cq_rule"]
        ruleResult = suggester.decideSuggestion(
            "default", ruleRow["suggestion_id"], "approved", reviewedBy="alice",
            evidenceHash=ruleRow["evidence_hash"], evidenceMode="enforce")
        assert ruleResult["status"] == "approved"
        engine = ForwardChainingEngine(store)
        assert engine.rule("risk_rule_v2") is not None
        assert len(store.listBaselines(scope="ontology_pipeline")) == 2


class TestCqExtensionEndpointAndFlag:
    @pytest.fixture
    def client(self, store):
        from neurova.api.endpoints import knowledge_schema_suggester

        app = FastAPI()
        app.include_router(knowledge_schema_suggester.router, prefix=PREFIX)
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = (
            lambda: dict(ADMIN)
        )
        return TestClient(app)

    def testDefaultOffBlocksEndpoints(self, client, store, monkeypatch):
        monkeypatch.delenv("NEUROVA_ONTOLOGY_CQ_EXTENSION", raising=False)
        resp = client.post(PREFIX + "/ontology/cq-extension/retrieve",
                           json={"cq_id": "CQ-03"})
        assert resp.status_code == 403, resp.text
        from neurova.knowledge.ontology.cq_extension import cqExtensionMode
        assert cqExtensionMode() == "off"
        monkeypatch.setenv("NEUROVA_ONTOLOGY_CQ_EXTENSION", "on")
        assert cqExtensionMode() == "on"

    def testEnabledRetrieveAndPropose(self, client, store, monkeypatch):
        from neurova.api.endpoints import knowledge_schema_suggester as endpoint

        _seedTBox(store)
        monkeypatch.setenv("NEUROVA_ONTOLOGY_CQ_EXTENSION", "on")
        resp = client.post(PREFIX + "/ontology/cq-extension/retrieve", json={
            "question": "哪些订单当前被归为高风险订单？", "limit": 4})
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert any(el["elementId"] == "high_risk_order" for el in data["elements"])

        monkeypatch.setattr(
            endpoint, "_llmCallOrNull",
            lambda request, tenant: (lambda prompt: json.dumps({
                "candidates": [{
                    "type": "term", "termId": "http_cq_term", "kind": "concept",
                    "label": "HTTP 候选", "rationale": "端点理由"}]},
                ensure_ascii=False)))
        resp = client.post(PREFIX + "/ontology/cq-extension/propose",
                           json={"cq_id": "CQ-03"})
        assert resp.status_code == 200, resp.text
        out = resp.json()["data"]
        assert out["status"] == "ok" and len(out["recorded"]) == 1

        monkeypatch.setattr(endpoint, "_llmCallOrNull", lambda request, tenant: None)
        resp = client.post(PREFIX + "/ontology/cq-extension/propose",
                           json={"cq_id": "CQ-03"})
        assert resp.status_code == 503, resp.text


def testEvalCaseFirstForExtensionPrompt():
    from neurova.benchmark.ontology_extension_cases import (
        SUBJECT_V1, assertCaseRedGreen, buildCqExtensionCases, registerCases,
    )
    from neurova.benchmark.suite_eval import validateCaseFirst

    registerCases()
    cases = [case for case in buildCqExtensionCases() if case.subject_id == SUBJECT_V1]
    assert cases, "prompt 文本必须有先 case 后修的 EvalCase"
    case = cases[0]
    oldAnswer = "这不是严格 JSON"
    newAnswer = json.dumps({"candidates": [{
        "type": "term", "termId": "x", "kind": "concept",
        "label": "示例", "rationale": "理由"}]}, ensure_ascii=False)
    assertCaseRedGreen(case, lambda p: oldAnswer, lambda p: newAnswer)
    coverage = validateCaseFirst([SUBJECT_V1])
    assert SUBJECT_V1 in coverage["covered"], coverage
