# -*- coding: utf-8 -*-
"""OC-4：形状语义补齐——concept 目标、SHACL 导出合法性与 native/pyshacl 对齐。

红灯覆盖（旧代码实跑）：
- concept 目标形状求值时被静默跳过（findings=[]）；
- minCount/maxCount 导出在 NodeShape 顶层，pyshacl ConstraintLoadError；
- sh:in 字符串值未加引号，导出不是合法 Turtle；
- datatype 约束未在 DSL 闭集内；
- class 约束 native 看主体类型、导出却挂 targetObjectsOf 看客体类型。
"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.export.shacl import exportShaclShapes
from neurova.knowledge.ontology.shapes import ShapeRegistry
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry
from neurova.knowledge.ontology.validation import OntologyValidationReport


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    yield s
    s.close()


@pytest.fixture
def registry(store):
    registry = OntologyTermRegistry(store)
    registry.registerMany([
        {"termId": "Order", "kind": "concept"},
        {"termId": "Customer", "kind": "concept"},
        {"termId": "hasStatus", "kind": "relation", "domain": ["Order"]},
        {"termId": "hasRiskLevel", "kind": "relation", "domain": ["Order"]},
    ])
    return registry


def _gate(store):
    return productionAdmissionGate(store, toolVersion="oc4")


def _admit(store, subject, predicate, obj, *, subjectTypeTermId=""):
    content = "%s %s %s" % (subject, predicate, obj)
    return _gate(store).admit(AdmissionRequest(
        agentId="default", subjectLabel=subject, predicateTermId=predicate, objectTerm=obj,
        subjectTypeTermId=subjectTypeTermId, content=content,
        assertions=[{"actorType": "pipeline", "actorId": "unit", "mediumRef": "unit:test",
                     "statementText": content}],
    ))


class TestConceptTargetShapes:
    def test_conceptShapeMinCountBlocksMissingProperty(self, store, registry):
        ShapeRegistry(store).register(
            tenantId="default", shapeId="order_status_required", targetKind="concept",
            targetTermId="Order", pathJson={"predicate": "hasStatus"},
            constraintKind="minCount", constraintJson={"minCount": 1},
            severity="violation", message="Order 必须有状态")

        with pytest.raises(ValueError, match="Order 必须有状态"):
            _admit(store, "订单D03", "hasRiskLevel", "High", subjectTypeTermId="Order")

    def test_conceptShapeMinCountPassesWhenPropertyPresent(self, store, registry):
        ShapeRegistry(store).register(
            tenantId="default", shapeId="order_status_required", targetKind="concept",
            targetTermId="Order", pathJson={"predicate": "hasStatus"},
            constraintKind="minCount", constraintJson={"minCount": 1},
            severity="violation", message="Order 必须有状态")

        assert _admit(store, "订单D04", "hasStatus", "open", subjectTypeTermId="Order")

    def test_conceptShapeMaxCountBlocksExtraValue(self, store, registry):
        ShapeRegistry(store).register(
            tenantId="default", shapeId="order_single_status", targetKind="concept",
            targetTermId="Order", pathJson={"predicate": "hasStatus"},
            constraintKind="maxCount", constraintJson={"maxCount": 1},
            severity="violation", message="Order 只能有一个状态")

        assert _admit(store, "订单D05", "hasStatus", "open", subjectTypeTermId="Order")
        with pytest.raises(ValueError, match="Order 只能有一个状态"):
            _admit(store, "订单D05", "hasStatus", "closed")

    def test_conceptShapeValueConstraintAppliesToExistingValues(self, store, registry):
        # 先落一条当时无形状的违规值，再注册形状并写无关谓词：concept 形状应看全量现有值
        assert _admit(store, "订单D06", "hasStatus", "bogus", subjectTypeTermId="Order")
        ShapeRegistry(store).register(
            tenantId="default", shapeId="order_status_enum", targetKind="concept",
            targetTermId="Order", pathJson={"predicate": "hasStatus"},
            constraintKind="in", constraintJson={"values": ["open", "closed"]},
            severity="violation", message="状态取值越界")
        with pytest.raises(ValueError, match="状态取值越界"):
            _admit(store, "订单D06", "hasRiskLevel", "High")

    def test_conceptShapeRequiresPathPredicate(self, store, registry):
        with pytest.raises(ValueError, match="path"):
            ShapeRegistry(store).register(
                tenantId="default", shapeId="bad_concept_shape", targetKind="concept",
                targetTermId="Order", pathJson={},
                constraintKind="minCount", constraintJson={"minCount": 1},
                severity="violation", message="missing path")


class TestExportValidityAndParity:
    def test_inStringExportParsesAsTurtle(self, store, registry):
        import rdflib
        pyshacl = pytest.importorskip("pyshacl")

        ShapeRegistry(store).register(
            tenantId="default", shapeId="risk_enum", targetKind="relation",
            targetTermId="hasRiskLevel", pathJson={"predicate": "hasRiskLevel"},
            constraintKind="in", constraintJson={"values": ["High", "Low"]},
            severity="violation", message="风险等级取值越界")

        doc = exportShaclShapes(store, tenantId="default")
        rdflib.Graph().parse(data=doc, format="turtle")
        assert '"High"@zh' in doc and '"Low"@zh' in doc
        shapesGraph = rdflib.Graph().parse(data=doc, format="turtle")
        okGraph = rdflib.Graph().parse(
            data=("@prefix kbg: <https://neurova.local/knowledge/> .\n"
                  "kbg:subj_x kbg:hasRiskLevel \"High\"@zh .\n"), format="turtle")
        badGraph = rdflib.Graph().parse(
            data=("@prefix kbg: <https://neurova.local/knowledge/> .\n"
                  "kbg:subj_x kbg:hasRiskLevel \"Huge\"@zh .\n"), format="turtle")
        assert pyshacl.validate(data_graph=okGraph, shacl_graph=shapesGraph,
                                inference="none")[0] is True
        assert pyshacl.validate(data_graph=badGraph, shacl_graph=shapesGraph,
                                inference="none")[0] is False

    def test_minCountExportValidForPyshacl(self, store, registry):
        pyshacl = pytest.importorskip("pyshacl")
        import rdflib

        ShapeRegistry(store).register(
            tenantId="default", shapeId="order_one_status", targetKind="relation",
            targetTermId="hasStatus", pathJson={"predicate": "hasStatus"},
            constraintKind="maxCount", constraintJson={"maxCount": 1},
            severity="violation", message="至多一个状态")

        doc = exportShaclShapes(store, tenantId="default")
        shapesGraph = rdflib.Graph().parse(data=doc, format="turtle")
        dataTtl = (
            "@prefix kbg: <https://neurova.local/knowledge/> .\n"
            "kbg:subj_x kbg:hasStatus \"open\"@zh ; kbg:hasStatus \"closed\"@zh .\n"
        )
        dataGraph = rdflib.Graph().parse(data=dataTtl, format="turtle")
        conforms, _r, _txt = pyshacl.validate(
            data_graph=dataGraph, shacl_graph=shapesGraph, inference="none")
        assert conforms is False, "两条 hasStatus 必须触发 maxCount 违规"

    def test_patternExportAnchorsLikeNativePrefixMatch(self, store, registry):
        pyshacl = pytest.importorskip("pyshacl")
        import rdflib

        ShapeRegistry(store).register(
            tenantId="default", shapeId="serial_prefix", targetKind="relation",
            targetTermId="hasStatus", pathJson={"predicate": "hasStatus"},
            constraintKind="pattern", constraintJson={"pattern": r"DEV-\d+"},
            severity="violation", message="序列号前缀")

        doc = exportShaclShapes(store, tenantId="default")
        shapesGraph = rdflib.Graph().parse(data=doc, format="turtle")
        # native re.match 从开头匹配：xDEV-123 不匹配
        dataGraph = rdflib.Graph().parse(
            data=("@prefix kbg: <https://neurova.local/knowledge/> .\n"
                  "kbg:subj_x kbg:hasStatus \"xDEV-123\"@zh .\n"),
            format="turtle")
        conforms, _r, _txt = pyshacl.validate(
            data_graph=dataGraph, shacl_graph=shapesGraph, inference="none")
        assert conforms is False, "pattern 应为前缀匹配，与 native re.match 对齐"

    def test_classConstraintExportTargetsSubjectsAndNativeChecksAssertedTypes(self, store, registry):
        import rdflib

        shapes = ShapeRegistry(store)
        shapes.register(
            tenantId="default", shapeId="risk_order_only", targetKind="relation",
            targetTermId="hasRiskLevel", pathJson={"predicate": "hasRiskLevel"},
            constraintKind="class", constraintJson={"class": "Customer"},
            severity="violation", message="风险等级只能挂客户")

        assert _admit(store, "订单D07", "is_a", "Order")
        request = AdmissionRequest(
            agentId="default", tenantId="default", subjectLabel="订单D07",
            predicateTermId="hasRiskLevel", objectTerm="High",
            content="订单D07 hasRiskLevel High",
            assertions=[{"actorType": "pipeline", "actorId": "unit",
                         "mediumRef": "unit:test",
                         "statementText": "订单D07 hasRiskLevel High"}],
        )
        validator = OntologyValidationReport(registry, shapes=shapes)
        findings = validator.findings(request, store.resolveSubjectKey("default", "订单D07"))
        assert any(f.get("rule") == "shape:risk_order_only" for f in findings), \
            "native class 约束必须看见 is_a 断言类型，并判 Order 不满足 Customer"

        doc = exportShaclShapes(store, tenantId="default")
        assert "sh:targetSubjectsOf kbg:hasRiskLevel" in doc
        assert "sh:class kbg:Customer" in doc
        rdflib.Graph().parse(data=doc, format="turtle")


class TestDatatypeConstraint:
    def test_datatypeConstraintLocksNumber(self, store, registry):
        ShapeRegistry(store).register(
            tenantId="default", shapeId="amount_number", targetKind="relation",
            targetTermId="hasRiskLevel", pathJson={"predicate": "hasRiskLevel"},
            constraintKind="datatype", constraintJson={"datatype": "number"},
            severity="violation", message="金额必须是数字")

        with pytest.raises(ValueError, match="金额必须是数字"):
            _admit(store, "订单D08", "hasRiskLevel", "not-a-number")
        assert _admit(store, "订单D08", "hasRiskLevel", "12.50")
        doc = exportShaclShapes(store, tenantId="default")
        assert "sh:pattern" in doc
        pyshacl = pytest.importorskip("pyshacl")
        import rdflib
        shapesGraph = rdflib.Graph().parse(data=doc, format="turtle")
        badGraph = rdflib.Graph().parse(
            data=("@prefix kbg: <https://neurova.local/knowledge/> .\n"
                  "kbg:subj_x kbg:hasRiskLevel \"not-a-number\"@zh .\n"),
            format="turtle")
        conforms, _r, _t = pyshacl.validate(
            data_graph=badGraph, shacl_graph=shapesGraph, inference="none")
        assert conforms is False, "非数字值必须触发 SHACL 词法校验失败"

    def test_unknownDatatypeRejected(self, store, registry):
        with pytest.raises(ValueError, match="datatype"):
            ShapeRegistry(store).register(
                tenantId="default", shapeId="bad_type", targetKind="relation",
                targetTermId="hasRiskLevel", pathJson={"predicate": "hasRiskLevel"},
                constraintKind="datatype", constraintJson={"datatype": "blob"},
                severity="violation", message="bad")
