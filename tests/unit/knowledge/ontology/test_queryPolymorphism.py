# -*- coding: utf-8 -*-
"""AK-2 多态查询与派生属性闭包（只读）。

判据来源：docs/04-plans/2026-12-16-reference-ak-ontology-query-enhancement-plan.md §3.3。
- ancestorTermIds / descendantTermIds 单源（isSubtypeOf 同源），环安全、封顶、租户隔离；
- derivedAttributes 只读视图（ancestors/descendants/children/domain/range/关系特征）；
- graph_walk includeSubtypes 显式开才传递展开，默认与旧行为一致；
- REST GET /ontology/terms/{term_id}/derived 登录可读、未知 404。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.graph_walk import GraphFactWalker
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


def _assertion(text: str) -> list:
    return [{"actorType": "pipeline", "actorId": "unit",
             "mediumRef": "unit:test", "statementText": text}]


@pytest.fixture
def kb(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "kb.db"))
    reg = OntologyTermRegistry(s)
    reg.registerMany([
        {"termId": "Order", "kind": "concept", "label": "订单"},
        {"termId": "HighRiskOrder", "kind": "concept", "label": "高风险订单",
         "parentTermId": "Order"},
        {"termId": "CriticalOrder", "kind": "concept", "label": "严重订单",
         "parentTermId": "HighRiskOrder"},
        {"termId": "related_to", "kind": "relation", "label": "相关于"},
        {"termId": "has_status", "kind": "relation", "label": "有状态",
         "parentTermId": "related_to", "domain": ["Order"], "rangeTerms": ["Order"]},
    ])
    gate = productionAdmissionGate(s)
    for subject, concept in (("订单D02", "HighRiskOrder"), ("订单D03", "CriticalOrder")):
        gate.admit(AdmissionRequest(
            agentId="default", subjectLabel=subject, predicateTermId="is_a",
            objectTerm=concept, content="%s is_a %s" % (subject, concept),
            assertions=_assertion("%s is_a %s" % (subject, concept))))
        reg.assignSubjectType(s.resolveSubjectKey("default", subject), concept)
    # 两跳链：订单D03 -> 李四 -> 项目Q
    for subject, predicate, obj in (("订单D03", "assigned_to", "李四"),
                                     ("李四", "works_on", "项目Q"),
                                     ("项目Q", "has_status", "进行中")):
        content = "%s %s %s" % (subject, predicate, obj)
        gate.admit(AdmissionRequest(
            agentId="default", subjectLabel=subject, predicateTermId=predicate,
            objectTerm=obj, content=content, assertions=_assertion(content)))
    yield s, reg
    s.close()


class TestHierarchyHelpers:
    def test_ancestorTermIds_nearestFirst(self, kb):
        _s, reg = kb
        assert reg.ancestorTermIds("CriticalOrder") == ["HighRiskOrder", "Order"]
        assert reg.ancestorTermIds("Order") == []
        assert reg.ancestorTermIds("no_such_term") == []
        assert reg.ancestorTermIds("CriticalOrder", maxDepth=1) == ["HighRiskOrder"]

    def test_descendantTermIds_transitiveAndDeterministic(self, kb):
        _s, reg = kb
        assert reg.descendantTermIds("Order") == ["HighRiskOrder", "CriticalOrder"]
        assert reg.descendantTermIds("Order", maxDepth=1) == ["HighRiskOrder"]
        assert reg.descendantTermIds("CriticalOrder") == []
        # 同库两次调用顺序一致（确定性排序）
        assert reg.descendantTermIds("Order") == reg.descendantTermIds("Order")

    def test_descendantTermIds_cap(self, kb):
        _s, reg = kb
        assert reg.descendantTermIds("Order", maxCount=1) == ["HighRiskOrder"]

    def test_isSubtypeOf_sameSourceEquivalence(self, kb):
        _s, reg = kb
        assert reg.isSubtypeOf("CriticalOrder", "Order") is True
        assert reg.isSubtypeOf("CriticalOrder", "HighRiskOrder") is True
        assert reg.isSubtypeOf("Order", "CriticalOrder") is False
        assert reg.isSubtypeOf("Order", "Order") is False
        assert reg.isSubtypeOf("missing", "Order") is False

    def test_tenantIsolation(self, kb):
        _s, reg = kb
        reg.register("OrderT", "concept", label="租户T订单", tenantId="t2")
        reg.register("SubT", "concept", label="租户T子类", parentTermId="OrderT",
                     tenantId="t2")
        assert reg.descendantTermIds("OrderT", tenantId="default") == []
        assert reg.descendantTermIds("OrderT", tenantId="t2") == ["SubT"]
        assert reg.ancestorTermIds("SubT", tenantId="default") == []
        assert reg.ancestorTermIds("SubT", tenantId="t2") == ["OrderT"]


class TestDerivedAttributes:
    def test_derivedViewShape(self, kb):
        _s, reg = kb
        view = reg.derivedAttributes("Order")
        assert view["term_id"] == "Order"
        assert view["kind"] == "concept"
        assert view["ancestors"] == []
        assert view["descendants"] == ["HighRiskOrder", "CriticalOrder"]
        assert view["children"] == ["HighRiskOrder"]
        assert view["truncated"] is False
        assert "domain_terms" in view and "range_terms" in view

    def test_derivedViewRelationDomainRangeUsesExistingHelpers(self, kb):
        _s, reg = kb
        view = reg.derivedAttributes("has_status")
        assert view["ancestors"] == ["related_to"]
        assert view["domain_terms"] == reg.domainOf("has_status")
        assert view["range_terms"] == reg.rangeOf("has_status")
        assert "Order" in view["domain_terms"]

    def test_derivedViewTruncatedFlag(self, kb):
        _s, reg = kb
        view = reg.derivedAttributes("Order", maxCount=1)
        assert view["descendants"] == ["HighRiskOrder"]
        assert view["truncated"] is True

    def test_derivedViewUnknownTermNone(self, kb):
        _s, reg = kb
        assert reg.derivedAttributes("no_such_term") is None


class TestGraphWalkSubtypes:
    def test_default_includeSubtypes_off_keeps_direct_children_only(self, kb):
        s, _reg = kb
        walker = GraphFactWalker(s, agentId="default")
        anchors = walker._expandedAnchors("Order", "default")
        key_high = s.resolveSubjectKey("default", "订单D02")
        key_critical = s.resolveSubjectKey("default", "订单D03")
        assert key_high in anchors, "直接子类实例应被默认展开命中"
        assert key_critical not in anchors, "默认不得传递展开孙类（旧行为）"

    def test_includeSubtypes_transitive_expands_grandchild(self, kb):
        s, _reg = kb
        walker = GraphFactWalker(s, agentId="default")
        anchors = walker._expandedAnchors("Order", "default", includeSubtypes=True)
        key_critical = s.resolveSubjectKey("default", "订单D03")
        assert key_critical in anchors

    def test_walkFromQuery_includeSubtypes_param_reaches_grandchild_chain(self, kb):
        s, _reg = kb
        walker = GraphFactWalker(s, agentId="default")
        defaultRows = walker.walkFromQuery("Order", maxHops=2, limit=8, tenantId="default")
        relaxedRows = walker.walkFromQuery(
            "Order", maxHops=2, limit=8, tenantId="default", includeSubtypes=True)
        assert any(r.get("object") == "项目Q" for r in relaxedRows), relaxedRows
        assert not any(r.get("object") == "项目Q" for r in defaultRows)


@pytest.fixture
def restClient(kb, monkeypatch):
    from neurova.api.endpoints import knowledge_ontology_read

    s, _reg = kb
    monkeypatch.setattr("neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s)
    app = FastAPI()
    app.include_router(knowledge_ontology_read.router, prefix="/v1/knowledge")
    app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
        lambda: {"user_id": "1", "username": "admin", "role": "admin",
                 "tenant_id": "default"}
    return TestClient(app)


class TestDerivedEndpoint:
    def test_derivedRouteReturnsView(self, restClient):
        resp = restClient.get("/v1/knowledge/ontology/terms/Order/derived")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["term_id"] == "Order"
        assert data["descendants"] == ["HighRiskOrder", "CriticalOrder"]

    def test_derivedRouteUnknown404(self, restClient):
        resp = restClient.get("/v1/knowledge/ontology/terms/nope/derived")
        assert resp.status_code == 404
