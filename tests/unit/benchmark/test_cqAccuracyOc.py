# -*- coding: utf-8 -*-
"""OC 批 CQ-30..34 独立 oracle 准确率实测（真实 store + 真模块 API）。"""

from __future__ import annotations

import pytest

from neurova.benchmark.cq_accuracy import evaluateCqAccuracy
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.foundation.admission import productionAdmissionGate


XML = (
    b'<?xml version="1.0"?>'
    b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
    b' xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"'
    b' xmlns:owl="http://www.w3.org/2002/07/owl#"'
    b' xmlns:sh="http://www.w3.org/ns/shacl#"'
    b' xmlns:ex="http://example.org/">'
    b'<owl:Class rdf:about="http://example.org/Customer"/>'
    b'<rdf:Description rdf:about="http://example.org/Customer">'
    b'<rdfs:subClassOf rdf:resource="http://example.org/Party"/></rdf:Description>'
    b'<sh:NodeShape rdf:about="http://example.org/Shape1">'
    b'<sh:targetClass rdf:resource="http://example.org/Customer"/></sh:NodeShape>'
    b'</rdf:RDF>'
)


@pytest.fixture
def ocStore(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq_oc.db"))
    registry = OntologyTermRegistry(store)
    registry.registerMany([
        {"termId": "Customer", "kind": "concept", "disjointWith": ["Organization"]},
        {"termId": "Organization", "kind": "concept"},
        {"termId": "hasName", "kind": "relation",
         "domain": ["Customer"], "rangeTerms": ["Customer"]},
        {"termId": "worksAt", "kind": "relation",
         "domain": ["Customer", "Organization"],
         "rangeTerms": ["Customer", "Organization"]},
        {"termId": "hasRisk", "kind": "relation"},
        {"termId": "hasCode", "kind": "relation"},
        {"termId": "hasAmount", "kind": "relation"},
    ])
    # CQ-30：多源坐标 + 合并跟随
    key = store.upsertSubject("default", "SubjectA", tenantId="default")
    store.linkSubjectSourceIds(
        "default", key,
        [{"sourceScope": "crm", "sourceId": "C001"},
         {"sourceScope": "erp", "sourceId": "A-9001"}],
        tenantId="default")
    # CQ-31：一条已 kept + 一条 pending
    a = store.upsertSubject("default", "Order Alpha", tenantId="default")
    b = store.upsertSubject("default", "Order Alpah", tenantId="default")
    rid = store.enqueueIdentityReview("default", b, a, 0.9, tenantId="default")
    store.resolveIdentityReview(rid, "kept", decidedBy="admin", reason="different",
                                tenantId="default")
    c = store.upsertSubject("default", "Invoice Beta", tenantId="default")
    d = store.upsertSubject("default", "Invoice Betb", tenantId="default")
    store.enqueueIdentityReview("default", d, c, 0.88, tenantId="default")
    # CQ-32：带 qualifier/confidence/validUntil 的事实
    store.upsertFact(
        "default", key, "hasRisk", "High", "SubjectA hasRisk High",
        qualifier={"unit": "kg"}, confidence=0.9,
        validUntil="2099-01-01T00:00:00+00:00", tenantId="default")
    # CQ-33：三类值约束形状
    from neurova.knowledge.ontology.shapes import ShapeRegistry
    shapes = ShapeRegistry(store)
    shapes.register(
        tenantId="default", shapeId="cq_risk_in", targetKind="relation",
        targetTermId="hasRisk", pathJson={"predicate": "hasRisk"},
        constraintKind="in", constraintJson={"values": ["High", "Low"]},
        severity="violation", message="risk enum")
    shapes.register(
        tenantId="default", shapeId="cq_code_pattern", targetKind="relation",
        targetTermId="hasCode", pathJson={"predicate": "hasCode"},
        constraintKind="pattern", constraintJson={"pattern": r"DEV-\d+"},
        severity="violation", message="code prefix")
    shapes.register(
        tenantId="default", shapeId="cq_amount_number", targetKind="relation",
        targetTermId="hasAmount", pathJson={"predicate": "hasAmount"},
        constraintKind="datatype", constraintJson={"datatype": "number"},
        severity="violation", message="amount number")
    # CQ-34：存档一个 RDF/XML 导入工件供预览 oracle 测量
    from neurova.knowledge.ontology.artifact_store import putArtifact
    putArtifact(store, "rdf_import", XML, tenantId="default")
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    yield store, engine
    store.close()


def _reports(store, engine):
    return {
        item["cqId"]: item
        for item in evaluateCqAccuracy(
            store, engine, tenantId="default", agentId="default",
            cqIds=["CQ-30", "CQ-31", "CQ-32", "CQ-33", "CQ-34"])
    }


def test_allOcCqReportsAreMeasuredWithFullAccuracy(ocStore):
    store, engine = ocStore
    reports = _reports(store, engine)
    for cqId in ("CQ-30", "CQ-31", "CQ-32", "CQ-33", "CQ-34"):
        report = reports[cqId]
        assert report["accuracyState"] == "measured", (cqId, report)
        assert report["accuracy"] == 1.0, (cqId, report)
        assert report["caseCount"] > 0, (cqId, report)
        assert report.get("accuracyBasis")


def test_cq30MismatchDropsAccuracy(ocStore, monkeypatch):
    store, engine = ocStore
    monkeypatch.setattr(store, "subjectKeyBySourceRef", lambda *a, **k: "wrong")
    report = _reports(store, engine)["CQ-30"]
    assert report["accuracyState"] == "measured"
    assert report["accuracy"] == 0.0


def test_cq32MismatchDropsAccuracy(ocStore, monkeypatch):
    store, engine = ocStore
    from neurova.knowledge.ontology import sparql_query

    original = sparql_query.runSparqlQuery
    monkeypatch.setattr(
        sparql_query, "runSparqlQuery",
        lambda *a, **k: {"variables": ["fact", "conf", "until"], "rows": [],
                         "row_count": 0, "truncated": False})
    report = _reports(store, engine)["CQ-32"]
    assert report["accuracyState"] == "measured"
    assert report["accuracy"] == 0.0
    monkeypatch.setattr(sparql_query, "runSparqlQuery", original)


def test_cq34MismatchDropsAccuracy(ocStore, monkeypatch):
    store, engine = ocStore
    from neurova.knowledge.ontology.export import owl as owl_export

    monkeypatch.setattr(owl_export, "exportOwlAxioms", lambda *a, **k: "")
    report = _reports(store, engine)["CQ-34"]
    assert report["accuracyState"] == "measured"
    assert report["accuracy"] < 1.0
