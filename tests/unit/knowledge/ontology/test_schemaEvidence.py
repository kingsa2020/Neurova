# -*- coding: utf-8 -*-
"""AJ-3（主文档 §5.3，P2）：schema 层编辑自带理由 + 证据锚点 + 确定性校验。

判据（先红后绿）：
- 确定性校验器：rationale 非空、evidenceRefs 闭集（fact/term/rule/shape/cq）存在，
  不依赖 LLM；缺理由/坏引用/不支持前缀分别记 issue 与 summary；
- `pipeline.run`：默认 shadow 只记账不拒绝，enforce 拒绝坏证据/缺理由且零落盘；
  per-proposal rationale 进 change_log reason（与 AJ-2 同一账）；
- `checkGate`：shadow 回执附 evidence，enforce 证据失败即 fail；
- 原型审批与 schema 建议审批回执展示 evidence，enforce 失败拒绝；
- 端点 `/ontology/pipeline/run` 支持 evidenceMode 且拒绝时 details 带 evidence。
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.enterprise.protocols import SourceSchema
from neurova.knowledge.enterprise.schema_catalog import SchemaCatalogStore
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.change_log import ChangeLog
from neurova.knowledge.ontology.pipeline import OntologyPipeline, checkGate
from neurova.knowledge.ontology.prototype_approval import approvePrototype
from neurova.knowledge.ontology.prototype_queue import (
    approveQueuedCandidate,
    enqueueCandidates,
    loadQueue,
)
from neurova.knowledge.ontology.schema_evidence import validateSchemaEditEvidence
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


def _seedRefs(store):
    """准备 fact/term/rule/shape 四类锚点供校验。"""
    registry = OntologyTermRegistry(store)
    registry.register("ev_relation", "relation", label="证据关系")
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine

    engine = ForwardChainingEngine(store)
    engine.registerRule("ev_rule", "network_device",
                        [{"atom": "is_a", "subject": "X", "object": "Y"}])
    ShapeRegistry(store).register(
        "default", "ev_shape", "relation", "in", {"values": ["x"]},
        targetTermId="ev_relation")
    subjectKey = store.upsertSubject("default", "证据主体")
    factId = store.upsertFact("default", subjectKey, "ev_relation", "证据客体",
                              "证据主体 ev_relation 证据客体")
    return registry, engine, factId


class TestSchemaEvidenceValidator:
    def testValidRationaleAndRefsPass(self, store):
        _registry, _engine, factId = _seedRefs(store)
        report = validateSchemaEditEvidence(store, "default", [{
            "targetType": "term", "targetId": "cand",
            "rationale": "依据现有事实与 CQ",
            "evidenceRefs": [
                "fact:%s" % factId, "term:ev_relation", "rule:ev_rule",
                "shape:ev_shape", "cq:CQ-03",
            ],
        }])
        assert report["verdict"] == "pass", report
        assert report["summary"]["total"] == 1 and report["summary"]["pass"] == 1
        assert len(report["items"][0]["resolvedRefs"]) == 5

    def testMissingRationaleAndRefsRecorded(self, store):
        report = validateSchemaEditEvidence(store, "default", [{
            "targetType": "term", "targetId": "cand_missing",
        }])
        assert report["verdict"] == "fail"
        item = report["items"][0]
        codes = {issue["code"] for issue in item["issues"]}
        assert "missing_rationale" in codes and "missing_evidence_refs" in codes
        assert report["summary"]["missingRationale"] == 1
        assert report["summary"]["missingEvidenceRefs"] == 1

    def testBadRefsRecordedDeterministically(self, store):
        _seedRefs(store)
        report = validateSchemaEditEvidence(store, "default", [{
            "rationale": "有理由", "evidenceRefs": [
                "fact:no_such_fact", "mystery:xx", "not_a_ref", "term:no_such_term",
            ],
        }])
        assert report["verdict"] == "fail"
        codes = [issue["code"] for issue in report["items"][0]["issues"]]
        assert codes.count("missing_ref") == 2
        assert "unsupported_ref" in codes
        assert "invalid_ref" in codes
        assert report["summary"]["invalidRefs"] == 3
        assert report["summary"]["unsupportedRefs"] == 1

    def testBareCqIdAccepted(self, store):
        report = validateSchemaEditEvidence(store, "default", [{
            "rationale": "指向 CQ", "evidenceRefs": ["CQ-03"],
        }])
        assert report["verdict"] == "pass", report


class TestPipelineEvidenceMode:
    def testShadowRecordsMissingEvidenceButApplies(self, store):
        pipeline = OntologyPipeline(store)
        result = pipeline.run(
            agentId="a1", tenantId="default",
            termUpserts=[{"termId": "ev_cand_shadow", "kind": "concept",
                          "label": "影子候选"}],
            factCandidates=[], createdBy="9", reason="批量理由")
        assert result["accepted"] is True
        assert result["evidence"]["mode"] == "shadow"
        assert result["evidence"]["verdict"] == "fail"
        assert result["evidence"]["summary"]["missingRationale"] == 1
        assert pipeline._registry.term("ev_cand_shadow") is not None
        row = next(e for e in ChangeLog(store).list(tenantId="default")
                   if e["target_id"] == "ev_cand_shadow")
        assert row["reason"] == "批量理由", "缺 rationale 时回退批量 reason"

    def testRationaleBecomesChangeLogReasonAndRefsPass(self, store):
        _registry, _engine, factId = _seedRefs(store)
        pipeline = OntologyPipeline(store)
        result = pipeline.run(
            agentId="a1", tenantId="default",
            termUpserts=[{"termId": "ev_cand_ok", "kind": "concept",
                          "label": "有据候选", "rationale": "依据事实锚点",
                          "evidenceRefs": ["fact:%s" % factId]}],
            factCandidates=[], createdBy="9", reason="批量理由")
        assert result["accepted"] is True
        assert result["evidence"]["verdict"] == "pass"
        assert result["evidence"]["items"][0]["resolvedRefs"][0]["kind"] == "fact"
        row = next(e for e in ChangeLog(store).list(tenantId="default")
                   if e["target_id"] == "ev_cand_ok")
        assert row["reason"] == "依据事实锚点", "per-proposal rationale 必须进 change_log reason"

    def testEnforceRejectsMissingRationaleWithZeroWrites(self, store):
        pipeline = OntologyPipeline(store)
        result = pipeline.run(
            agentId="a1", tenantId="default",
            termUpserts=[{"termId": "ev_cand_blocked", "kind": "concept",
                          "label": "被拒候选"}],
            factCandidates=[], evidenceMode="enforce")
        assert result["accepted"] is False
        assert result["evidence"]["mode"] == "enforce"
        assert result["evidence"]["verdict"] == "fail"
        assert pipeline._registry.term("ev_cand_blocked") is None, "enforce 拒绝必须零落盘"
        assert list(store.listBaselines(scope="ontology_pipeline")) == []

    def testEnforceRejectsMissingRefWithZeroWrites(self, store):
        pipeline = OntologyPipeline(store)
        result = pipeline.run(
            agentId="a1", tenantId="default",
            termUpserts=[{"termId": "ev_cand_badref", "kind": "concept",
                          "rationale": "有理由", "evidenceRefs": ["fact:ghost"]}],
            factCandidates=[], evidenceMode="enforce")
        assert result["accepted"] is False
        assert result["evidence"]["items"][0]["issues"][0]["code"] == "missing_ref"
        assert pipeline._registry.term("ev_cand_badref") is None

    def testInvalidEvidenceModeRejected(self, store):
        pipeline = OntologyPipeline(store)
        with pytest.raises(ValueError, match="evidenceMode"):
            pipeline.run(agentId="a1", evidenceMode="wrong")


class TestCheckGateEvidence:
    def testShadowAddsEvidenceReceiptWithoutChangingGate(self, store):
        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "ev_gate_shadow", "kind": "concept"}])
        assert out["gate"] == "pass"
        assert out["evidence"]["mode"] == "shadow"
        assert out["evidence"]["verdict"] == "fail"

    def testEnforceFailsOnMissingEvidence(self, store):
        out = checkGate(store, "default", "default",
                        termUpserts=[{"termId": "ev_gate_enforce", "kind": "concept"}],
                        evidenceMode="enforce")
        assert out["gate"] == "fail"
        assert any("evidence" in reason for reason in out["reasons"]), out["reasons"]


class TestPipelineEndpointEvidence:
    @pytest.fixture
    def client(self, store):
        from neurova.api.endpoints import knowledge_ontology

        app = FastAPI()
        app.include_router(knowledge_ontology.router, prefix=PREFIX)
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = (
            lambda: dict(ADMIN)
        )
        return TestClient(app)

    def testEndpointEnforceRejectsWithEvidenceDetail(self, client, store):
        resp = client.post(PREFIX + "/ontology/pipeline/run", json={
            "agentId": "a1",
            "termUpserts": [{"termId": "ev_http_blocked", "kind": "concept"}],
            "evidenceMode": "enforce",
            "reason": "端点拒绝验证",
        })
        assert resp.status_code == 400, resp.text
        detail = resp.json()["detail"]
        assert detail["evidence"]["mode"] == "enforce"
        assert detail["evidence"]["verdict"] == "fail"

    def testEndpointShadowAcceptsWithEvidenceReceipt(self, client, store):
        resp = client.post(PREFIX + "/ontology/pipeline/run", json={
            "agentId": "a1",
            "termUpserts": [{
                "termId": "ev_http_ok", "kind": "concept", "label": "端点候选",
                "rationale": "端到端理由", "evidenceRefs": ["term:is_a"],
            }],
            "evidenceMode": "shadow",
            "reason": "端点理由",
        })
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["evidence"]["verdict"] == "pass"
        assert data["evidence"]["summary"]["pass"] == 1

    def testShapeEndpointEvidenceEnforce(self, client, store):
        baseBody = {
            "shape_id": "ev_http_shape", "target_kind": "relation",
            "target_term_id": "is_a", "constraint_kind": "in",
            "constraint": {"values": ["x"]},
        }
        resp = client.post(PREFIX + "/ontology/shapes",
                           params={"evidence_mode": "enforce"}, json=baseBody)
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"]["evidence"]["verdict"] == "fail"
        resp = client.post(
            PREFIX + "/ontology/shapes", params={"evidence_mode": "enforce"},
            json={**baseBody, "rationale": "依据 CQ", "evidence_refs": ["cq:CQ-03"]})
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["evidence"]["verdict"] == "pass"
        assert data["shape"]["shape_id"] == "ev_http_shape"


class TestPrototypeAndSchemaEvidence:
    def testPrototypeQueuePreservesEvidenceAndReceiptShowsIt(self, store, tmp_path):
        registry = OntologyTermRegistry(store)
        path = tmp_path / "prototype_queue.jsonl"
        enqueueCandidates(path, [{
            "code": 0, "suggestedLabel": "EvPrototype", "support": 2,
            "purity": 1.0, "rationale": "聚类高纯簇", "evidenceRefs": ["term:is_a"],
        }])
        row = loadQueue(path)[0]
        assert row["rationale"] == "聚类高纯簇"
        assert row["evidenceRefs"] == ["term:is_a"]
        receipt = approveQueuedCandidate(
            registry, path, row["candidateId"], approvedBy="calibrator")
        assert receipt["evidence"]["verdict"] == "pass", receipt.get("evidence")
        assert receipt["status"] == "approved"

    def testPrototypeEnforceRejectsMissingEvidence(self, store):
        registry = OntologyTermRegistry(store)
        with pytest.raises(ValueError, match="evidence"):
            approvePrototype(registry, {"suggestedLabel": "EvBlocked"},
                             approvedBy="calibrator", evidenceMode="enforce")
        assert registry.term("EvBlocked") is None

    def _suggestionWithPayload(self, store, payloadExtra):
        cat = SchemaCatalogStore(store)
        cat.ingestSchema("default", "erp", "sql", SourceSchema(
            sourceId="erp", sourceType="sql",
            tables=[{"name": "customers", "columns": [
                {"name": "id", "type": "INTEGER"},
                {"name": "name", "type": "TEXT"}]}]))
        suggester = SchemaSuggester(store, catalog=cat)
        suggester.runForSource("default", "erp")
        row = suggester.listSuggestions("default")[0]
        payload = dict(row["payload"])
        payload.update(payloadExtra)
        with store._lock, store._conn:
            store._conn.execute(
                "UPDATE ontology_schema_suggestions SET payload_json = ?"
                " WHERE suggestion_id = ?",
                (json.dumps(payload, ensure_ascii=False), row["suggestion_id"]))
        return suggester, row, payload

    def testSchemaSuggestionApprovalReceiptShowsEvidence(self, store):
        suggester, row, payload = self._suggestionWithPayload(store, {
            "rationale": "目录表映射", "evidenceRefs": ["term:is_a"]})
        result = suggester.decideSuggestion(
            "default", row["suggestion_id"], "approved",
            reviewedBy="admin", evidenceHash=row["evidence_hash"],
            evidenceMode="shadow")
        assert result["status"] == "approved"
        assert result["evidence"]["verdict"] == "pass", result.get("evidence")
        assert result["evidence"]["items"][0]["targetType"] == "schema_suggestion"

    def testSchemaSuggestionEnforceRejectsMissingEvidence(self, store):
        suggester, row, _payload = self._suggestionWithPayload(store, {})
        with pytest.raises(ValueError, match="evidence"):
            suggester.decideSuggestion(
                "default", row["suggestion_id"], "approved",
                reviewedBy="admin", evidenceHash=row["evidence_hash"],
                evidenceMode="enforce")
        remaining = suggester.listSuggestions("default", status="pending")
        assert any(item["suggestion_id"] == row["suggestion_id"] for item in remaining)
        registry = OntologyTermRegistry(store)
        assert registry.term("Customers") is None
