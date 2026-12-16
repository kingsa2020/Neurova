# -*- coding: utf-8 -*-
"""本体写面变更审计账覆盖率（修复漂移：ontology_change_log 此前仅 rollback 写入）。

判据（对照 docs/08-research/reference_aj_vs_neurova_ontology_evolution_evaluation_2026-12-16.md §0.4）：
- 术语/规则/形状的常规写（register/declarePartial/dropTerm、registerRule/dropRule、
  ShapeRegistry.register/delete）各落一行 ontology_change_log，带 before/after/actor/reason；
- pipeline.run 为已应用术语/规则落账（含 baseline_id）；整批拒绝/失败回滚零落账；
- rollback 的删除/恢复行都带 before/after 快照；
- 审批桥（关系候选/schema 建议/原型）落账并带审批人；
- 写端点（POST/PUT/DELETE /ontology/terms）落账并带操作人；
- 默认种子（builtin terms/upper-lite/rules）属基础设施补种，不产生审计行。
"""

from __future__ import annotations

import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.enterprise.protocols import SourceSchema
from neurova.knowledge.enterprise.schema_catalog import SchemaCatalogStore
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.change_log import ChangeLog
from neurova.knowledge.ontology.pipeline import OntologyPipeline
from neurova.knowledge.ontology.prototype_approval import approvePrototype
from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.schema_suggester import SchemaSuggester
from neurova.knowledge.ontology.shapes import ShapeRegistry
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

ADMIN = {"user_id": "9", "username": "admin", "role": "admin", "tenant_id": "default"}
PREFIX = "/v1/knowledge"


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s
    )
    yield s
    s.close()


def _rows(store, target_id: str = "") -> list:
    entries = ChangeLog(store).list(tenantId="default", limit=500)
    if target_id:
        entries = [e for e in entries if e["target_id"] == target_id]
    return entries


class TestRegistryWritesRecordChangeLog:
    def testSeedsDoNotWriteChangeLog(self, store):
        """基础设施补种（builtin terms/upper-lite/rules）不是用户变更，不落审计行。"""
        OntologyTermRegistry(store)
        ForwardChainingEngine(store)
        assert _rows(store) == [], "种子补种不应写 ontology_change_log"

    def testTermLifecycleWritesBeforeAfterActorReason(self, store):
        registry = OntologyTermRegistry(store)
        registry.register(
            "aj_person", "concept", label="人员", actorId="alice", reason="首次登记")

        entries = _rows(store, "aj_person")
        assert len(entries) == 1, "register 必须落一行 change_log"
        created = entries[0]
        assert created["target_type"] == "term"
        assert created["action"] == "create"
        assert created["actor"] == "alice"
        assert created["reason"] == "首次登记"
        assert json.loads(created["before_json"]) == {}
        after = json.loads(created["after_json"])
        assert after["term_id"] == "aj_person" and after["kind"] == "concept"

        registry.declarePartial(
            "aj_person", "concept", {"label": "人员（改）"}, tenantId="default",
            actorId="bob", reason="改名")
        entries = _rows(store, "aj_person")
        assert len(entries) == 2, "declarePartial 必须落一行 update"
        updated = entries[-1]
        assert updated["action"] == "update"
        assert updated["actor"] == "bob"
        before = json.loads(updated["before_json"])
        after = json.loads(updated["after_json"])
        assert before["label"] == "人员" and after["label"] == "人员（改）"

        registry.dropTerm("aj_person", tenantId="default", actorId="carol", reason="清理")
        entries = _rows(store, "aj_person")
        assert len(entries) == 3, "dropTerm 必须落一行 delete"
        deleted = entries[-1]
        assert deleted["action"] == "delete"
        assert deleted["actor"] == "carol"
        assert json.loads(deleted["before_json"])["term_id"] == "aj_person"
        assert json.loads(deleted["after_json"]) == {}

    def testRuleLifecycleWritesBeforeAfter(self, store):
        engine = ForwardChainingEngine(store)
        engine.registerRule(
            "r_person_part", "subconcept",
            [{"atom": "is_a", "subject": "X", "object": "Y"}],
            actorId="alice", reason="规则初版")

        entries = _rows(store, "r_person_part")
        assert len(entries) == 1, "registerRule 必须落一行 change_log"
        assert entries[0]["target_type"] == "rule"
        assert entries[0]["action"] == "create"
        assert entries[0]["actor"] == "alice"
        assert json.loads(entries[0]["before_json"]) == {}
        assert json.loads(entries[0]["after_json"])["rule_id"] == "r_person_part"

        engine.dropRule(
            "r_person_part", reason="规则退场", tenantId="default", actorId="bob")
        entries = _rows(store, "r_person_part")
        assert len(entries) == 2, "dropRule 必须落一行 delete"
        assert entries[-1]["action"] == "delete"
        assert entries[-1]["actor"] == "bob"
        assert json.loads(entries[-1]["before_json"])["rule_id"] == "r_person_part"
        assert json.loads(entries[-1]["after_json"]) == {}

    def testShapeLifecycleWritesBeforeAfter(self, store):
        shapes = ShapeRegistry(store)
        shapes.register(
            "default", "s_require_code", "relation", "in",
            {"values": ["x"]}, targetTermId="p", actorId="alice", reason="形状登记")
        entries = _rows(store, "s_require_code")
        assert len(entries) == 1, "ShapeRegistry.register 必须落一行 change_log"
        assert entries[0]["target_type"] == "shape"
        assert entries[0]["action"] == "create"
        assert entries[0]["actor"] == "alice"
        assert json.loads(entries[0]["before_json"]) == {}
        assert json.loads(entries[0]["after_json"])["shape_id"] == "s_require_code"

        shapes.delete("s_require_code", tenantId="default", actorId="bob", reason="删除")
        entries = _rows(store, "s_require_code")
        assert len(entries) == 2
        assert entries[-1]["action"] == "delete"
        assert json.loads(entries[-1]["before_json"])["shape_id"] == "s_require_code"
        assert json.loads(entries[-1]["after_json"]) == {}


class TestPipelineWritesRecordChangeLog:
    def testRunWritesAppliedTermsAndRulesWithBaseline(self, store):
        pipeline = OntologyPipeline(store)
        result = pipeline.run(
            agentId="a1", tenantId="default",
            termUpserts=[
                {"termId": "device", "kind": "concept", "label": "设备"},
                {"termId": "router", "kind": "concept", "label": "路由器",
                 "parentTermId": "device"},
            ],
            ruleRegistrations=[
                {"ruleId": "device_rule", "headPredicate": "network_device",
                 "body": [{"atom": "is_a", "subject": "X", "object": "Y"}]},
            ],
            factCandidates=[],
            createdBy="9", reason="首次成版")
        assert result["accepted"] is True

        deviceRows = _rows(store, "device")
        assert len(deviceRows) == 1
        assert deviceRows[0]["action"] == "create"
        assert deviceRows[0]["actor"] == "9"
        assert deviceRows[0]["reason"] == "首次成版"
        assert deviceRows[0]["baseline_id"] == result["baselineId"]
        assert json.loads(deviceRows[0]["after_json"])["label"] == "设备"

        ruleRows = _rows(store, "device_rule")
        assert len(ruleRows) == 1
        assert ruleRows[0]["target_type"] == "rule"
        assert ruleRows[0]["action"] == "create"
        assert ruleRows[0]["baseline_id"] == result["baselineId"]

    def testRejectedBatchWritesNoChangeLogRows(self, store):
        registry = OntologyTermRegistry(store)
        registry.registerMany([
            {"termId": "person", "kind": "concept"},
            {"termId": "city", "kind": "concept"},
            {"termId": "lives_in", "kind": "relation", "domain": ["person"]},
        ])
        key = store.upsertSubject("a1", "甲")
        registry.assignSubjectType(key, "city")
        pipeline = OntologyPipeline(store)
        result = pipeline.run(
            agentId="a1", tenantId="default",
            termUpserts=[{"termId": "device", "kind": "concept"}],
            factCandidates=[{"subjectLabel": "甲", "predicateTermId": "lives_in",
                             "objectTerm": "某某市"}])
        # 整批拒绝（dry-run 阶段 violation）；不落术语、不落账
        assert result["accepted"] is False
        assert _rows(store, "device") == []

    def testRollbackRowsCarryBeforeAfterSnapshots(self, store):
        pipeline = OntologyPipeline(store)
        shapes = ShapeRegistry(store)
        shapes.register("default", "s_base", "relation", "in", {"values": ["a"]},
                        targetTermId="is_a")
        baseline = pipeline.run(
            agentId="a1", tenantId="default",
            termUpserts=[{"termId": "device", "kind": "concept", "label": "设备"}],
            ruleRegistrations=[
                {"ruleId": "r_base", "headPredicate": "network_device",
                 "body": [{"atom": "is_a", "subject": "X", "object": "Y"}]},
            ],
            factCandidates=[], createdBy="9", reason="基线")
        baselineId = baseline["baselineId"]

        # 基线后改术语、改规则、删形状、加规则/术语/形状 → 回滚时各有删除/恢复快照
        registry = OntologyTermRegistry(store)
        registry.declarePartial("device", "concept", {"label": "设备（改）"})
        registry.register("extra_term", "concept", label="多余")
        engine = ForwardChainingEngine(store)
        engine.registerRule("r_base", "network_device",
                            [{"atom": "is_a", "subject": "X", "object": "Y"},
                             {"atom": "is_a", "subject": "Y", "object": "Z"}])
        engine.registerRule("extra_rule", "network_device",
                            [{"atom": "is_a", "subject": "X", "object": "Y"}])
        shapes.delete("s_base")
        shapes.register("default", "s_extra", "relation", "in", {"values": ["b"]},
                        targetTermId="is_a")

        pipeline.rollback(toBaselineId=baselineId, tenantId="default", actor="auditor")

        entries = ChangeLog(store).list(tenantId="default", limit=500)
        rollbackRows = [e for e in entries if e["action"].startswith("rollback_")]
        termRestore = [e for e in rollbackRows if e["action"] == "rollback_restore"
                       and e["target_type"] == "term" and e["target_id"] == "device"]
        assert termRestore, "术语恢复必须落 rollback_restore"
        assert json.loads(termRestore[-1]["before_json"])["label"] == "设备（改）"
        assert json.loads(termRestore[-1]["after_json"])["label"] == "设备"
        assert termRestore[-1]["baseline_id"] == baselineId

        termDelete = [e for e in rollbackRows if e["action"] == "rollback_delete"
                      and e["target_type"] == "term" and e["target_id"] == "extra_term"]
        assert termDelete, "术语删除必须落 rollback_delete"
        assert json.loads(termDelete[-1]["before_json"])["term_id"] == "extra_term"
        assert json.loads(termDelete[-1]["after_json"]) == {}

        ruleRestore = [e for e in rollbackRows if e["action"] == "rollback_restore"
                       and e["target_type"] == "rule" and e["target_id"] == "r_base"]
        assert ruleRestore, "规则恢复必须落 rollback_restore"
        assert json.loads(ruleRestore[-1]["before_json"])["rule_id"] == "r_base"
        assert json.loads(ruleRestore[-1]["after_json"])["rule_id"] == "r_base"

        ruleDelete = [e for e in rollbackRows if e["action"] == "rollback_delete"
                      and e["target_type"] == "rule" and e["target_id"] == "extra_rule"]
        assert ruleDelete, "规则删除必须落 rollback_delete"
        assert json.loads(ruleDelete[-1]["before_json"])["rule_id"] == "extra_rule"
        assert json.loads(ruleDelete[-1]["after_json"]) == {}

        shapeDelete = [e for e in rollbackRows if e["action"] == "rollback_delete"
                       and e["target_type"] == "shape" and e["target_id"] == "s_extra"]
        assert shapeDelete, "基线外形状必须落 rollback_delete 且带删除前快照"
        assert json.loads(shapeDelete[-1]["before_json"])["shape_id"] == "s_extra"
        assert json.loads(shapeDelete[-1]["after_json"]) == {}

        shapeRestore = [e for e in rollbackRows if e["action"] == "rollback_restore"
                        and e["target_type"] == "shape" and e["target_id"] == "s_base"]
        assert shapeRestore, "被删形状恢复必须落 rollback_restore 带前后快照"
        assert json.loads(shapeRestore[-1]["after_json"])["shape_id"] == "s_base"


class TestApprovalBridgesRecordChangeLog:
    def testRelationCandidateApproveWritesActorTermRow(self, store):
        registry = OntologyTermRegistry(store)
        candidates = RelationCandidateStore(store)
        surface = "works_for"
        sourceText = "张三 works_for 某公司"
        candidateId = candidates.record("default", surface, "entry-1", sourceText, 0.8)
        assert candidateId
        evidenceHash = hashlib.sha256(sourceText.encode("utf-8")).hexdigest()[:16]
        candidates.approve(
            str(candidateId), tenantId="default", reviewedBy="alice",
            termRegistry=registry, evidenceHash=evidenceHash)
        entries = _rows(store, "worksfor")
        assert entries, "关系候选批准必须落术语审计行"
        assert entries[-1]["target_type"] == "term"
        assert entries[-1]["action"] == "create"
        assert entries[-1]["actor"] == "alice"

    def testSchemaSuggestionApproveWritesActorTermRow(self, store):
        cat = SchemaCatalogStore(store)
        cat.ingestSchema("default", "erp", "sql", SourceSchema(
            sourceId="erp", sourceType="sql",
            tables=[{"name": "customers", "columns": [
                {"name": "id", "type": "INTEGER"},
                {"name": "name", "type": "TEXT"}]}]))
        suggester = SchemaSuggester(store, catalog=cat)
        suggester.runForSource("default", "erp")
        suggestion = suggester.listSuggestions("default")[0]
        suggester.decideSuggestion(
            "default", suggestion["suggestion_id"], "approved",
            reviewedBy="admin", evidenceHash=suggestion["evidence_hash"])
        entries = _rows(store, "Customers")
        assert entries, "schema 建议批准必须落术语审计行"
        assert entries[-1]["target_type"] == "term"
        assert entries[-1]["action"] == "create"
        assert entries[-1]["actor"] == "admin"

    def testPrototypeApprovalWritesActorTermRow(self, store):
        registry = OntologyTermRegistry(store)
        approvePrototype(
            registry,
            {"code": 1, "suggestedLabel": "Order", "support": 2, "purity": 1.0},
            approvedBy="calibrator")
        entries = _rows(store, "Order")
        assert entries, "原型审批必须落术语审计行"
        assert entries[-1]["target_type"] == "term"
        assert entries[-1]["action"] == "create"
        assert entries[-1]["actor"] == "calibrator"


class TestEndpointWriteRecordsChangeLog:
    @pytest.fixture
    def client(self, store):
        from neurova.api.endpoints import knowledge_ontology

        app = FastAPI()
        app.include_router(knowledge_ontology.router, prefix=PREFIX)
        holder = {"user": dict(ADMIN)}
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = (
            lambda: holder["user"]
        )
        return TestClient(app)

    def testTermEndpointsLogActorAndSnapshots(self, client, store):
        resp = client.post(PREFIX + "/ontology/terms", json={
            "term_id": "t_new", "kind": "concept", "label": "新术语",
            "basis": "端点登记"})
        assert resp.status_code == 200, resp.text
        entries = _rows(store, "t_new")
        assert entries, "POST /ontology/terms 必须落 change_log"
        assert entries[-1]["action"] == "create"
        assert entries[-1]["actor"] == "admin"
        assert entries[-1]["reason"] == "端点登记"

        resp = client.put(PREFIX + "/ontology/terms/t_new", json={
            "kind": "concept", "label": "新术语（改）", "basis": "端点改名"})
        assert resp.status_code == 200, resp.text
        entries = _rows(store, "t_new")
        assert entries[-1]["action"] == "update"
        assert json.loads(entries[-1]["after_json"])["label"] == "新术语（改）"

        resp = client.delete(PREFIX + "/ontology/terms/t_new",
                             params={"basis": "端点删除"})
        assert resp.status_code == 200, resp.text
        entries = _rows(store, "t_new")
        assert entries[-1]["action"] == "delete"
        assert json.loads(entries[-1]["before_json"])["label"] == "新术语（改）"
