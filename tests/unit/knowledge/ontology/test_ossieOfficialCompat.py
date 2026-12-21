# -*- coding: utf-8 -*-
"""UO-8：Apache Ossie 官方 ontology 文档兼容层判据（0.3.0.dev0 schema）。

- 导出文档符合规范形状：version/name/concepts/concepts[].type/relationships[].verbalizes；
- 自有字段进 annotations（规范允许的开放集合），扩展信息不丢；
- 往返：导出 → 导入预检零落库 → apply 后核心声明一致（父类/定义/领域值域/数据类型/基数/别名）；
- 规范校验：版本不符、缺必填、未知字段、缺 verbalizes、角色引用未声明概念都要显式报错；
- 原生 Ossie 风格文档的 definition 往返修补（此前 description 读空）；
- REST：export.ossie.yaml?profile=ossie 输出官方文档；import-ossie 自动识别官方文档。
"""

from __future__ import annotations

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import ossie_official
from neurova.knowledge.ontology.ossie import exportOssie, importOssie
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

ADMIN = {"user_id": "9", "username": "admin", "role": "admin", "tenant_id": "default"}
PREFIX = "/v1/knowledge"


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = KnowledgeFactStore(str(tmp_path / "uo8_ossie_official.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s
    )
    yield s
    s.close()


@pytest.fixture
def client(store):
    from neurova.api.endpoints import knowledge_ossie

    app = FastAPI()
    app.include_router(knowledge_ossie.router, prefix=PREFIX)
    app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
        lambda: dict(ADMIN)
    return TestClient(app)


def _seed(store):
    registry = OntologyTermRegistry(store)
    registry.register("Order", "concept", label="订单",
                      definition="客户购买请求", aliases=["采购单"])
    registry.register("OrderLine", "concept", label="订单明细", parentTermId="Order",
                      definition="订单内的商品行")
    registry.register("amount", "property", label="金额", datatype="number",
                      definition="订单总金额")
    registry.register("hasItem", "relation", label="有明细", definition="订单包含明细",
                      domain=["Order"], rangeTerms=["OrderLine"], cardinality=1,
                      aliases=["含明细"])
    return registry


class TestOssieOfficialExport:
    def testDocumentMatchesSpecShape(self, store):
        _seed(store)
        doc = ossie_official.exportOssieOntology(store, "default")

        assert doc["version"] == ossie_official.OSSIE_ONTOLOGY_SPEC_VERSION
        assert doc["name"]
        assert isinstance(doc["concepts"], list) and doc["concepts"]
        assert doc["prefixes"]["kbg"] == "https://neurova.local/knowledge/"

        concepts = {c["name"]: c for c in doc["concepts"]}
        order = concepts["Order"]
        assert order["type"] == "EntityType"
        assert order["description"] == "客户购买请求"
        assert order["iri"] == "kbg:Order"
        assert order["annotations"]["neurova"]["aliases"] == ["采购单"]

        line = concepts["OrderLine"]
        assert line["extends"] == ["Order"]

        amount = concepts["amount"]
        assert amount["type"] == "ValueType"
        assert amount["extends"] == ["Decimal"]

        rels = {r["name"]: r for r in order.get("relationships") or []}
        hasItem = rels["hasItem"]
        assert hasItem["verbalizes"], "Ossie 关系必须有非空 verbalizes"
        assert hasItem["roles"] == [{"concept": "OrderLine"}]
        assert hasItem["multiplicity"] == "ManyToOne"
        assert hasItem["annotations"]["neurova"]["cardinality"] == 1

        report = ossie_official.validateOssieOntologyDocument(doc)
        assert report["valid"] is True
        assert report["errors"] == []

    def testExportDeterministic(self, store):
        _seed(store)
        first = ossie_official.exportOssieOntology(store, "default")
        second = ossie_official.exportOssieOntology(store, "default")
        assert first == second, "同一库两次导出必须一致（无时间戳/无随机量）"


class TestOssieOfficialImport:
    def testRoundTripDryRunThenApply(self, store, tmp_path):
        _seed(store)
        doc = ossie_official.exportOssieOntology(store, "default")

        fresh = KnowledgeFactStore(str(tmp_path / "uo8_ossie_target.db"))
        try:
            dry = ossie_official.importOssieOntology(
                fresh, doc, tenantId="default", apply=False)
            assert dry["accepted"] is False
            assert dry["dry_run"] is True
            assert dry["preflight"] == []
            assert dry["terms"] >= 4
            assert OntologyTermRegistry(fresh).term("Order") is None

            applied = ossie_official.importOssieOntology(
                fresh, doc, tenantId="default", apply=True,
                createdBy="9", reason="UO-8 往返")
            assert applied["accepted"] is True
            assert applied["baselineId"]

            registry = OntologyTermRegistry(fresh)
            order = registry.term("Order")
            assert order["label"] == "订单"
            assert order["definition"] == "客户购买请求"
            assert order["aliases"] == ["采购单"]

            line = registry.term("OrderLine")
            assert line["parent_term_id"] == "Order"
            assert line["definition"] == "订单内的商品行"

            amount = registry.term("amount")
            assert amount["kind"] == "property"
            assert amount["datatype"] == "number"

            hasItem = registry.term("hasItem")
            assert hasItem["kind"] == "relation"
            assert hasItem["domain_terms"] == ["Order"]
            assert hasItem["range_terms"] == ["OrderLine"]
            assert hasItem["cardinality"] == 1
            assert hasItem["aliases"] == ["含明细"]
        finally:
            fresh.close()

    def testInvalidDocumentsReportErrors(self):
        base = {
            "version": ossie_official.OSSIE_ONTOLOGY_SPEC_VERSION,
            "name": "demo",
            "concepts": [{"name": "Order", "type": "EntityType"}],
        }
        assert ossie_official.validateOssieOntologyDocument(base)["valid"] is True

        wrongVersion = {**base, "version": "1.0.0"}
        report = ossie_official.validateOssieOntologyDocument(wrongVersion)
        assert report["valid"] is False
        assert any("version" in e for e in report["errors"])
        with pytest.raises(ValueError, match="version"):
            ossie_official.importOssieOntology(None, wrongVersion, apply=False)

        unknownTop = {**base, "unexpected": 1}
        report = ossie_official.validateOssieOntologyDocument(unknownTop)
        assert report["valid"] is False
        assert any("unexpected" in e for e in report["errors"])

        badType = {**base, "concepts": [{"name": "Order", "type": "Thing"}]}
        assert ossie_official.validateOssieOntologyDocument(badType)["valid"] is False

        missingVerbalizes = {
            **base,
            "concepts": [{
                "name": "Order", "type": "EntityType",
                "relationships": [{"name": "hasItem", "roles": [{"concept": "Order"}]}],
            }],
        }
        report = ossie_official.validateOssieOntologyDocument(missingVerbalizes)
        assert report["valid"] is False
        assert any("verbalizes" in e for e in report["errors"])

        unknownRole = {
            **base,
            "concepts": [{
                "name": "Order", "type": "EntityType",
                "relationships": [{
                    "name": "hasItem", "roles": [{"concept": "Ghost"}],
                    "verbalizes": ["Order hasItem Ghost"],
                }],
            }],
        }
        report = ossie_official.validateOssieOntologyDocument(unknownRole)
        assert report["valid"] is False
        assert any("Ghost" in e for e in report["errors"])

    def testUnknownParentIsPreflightFindingNotSilent(self, tmp_path):
        doc = {
            "version": ossie_official.OSSIE_ONTOLOGY_SPEC_VERSION,
            "name": "demo",
            "concepts": [{"name": "Child", "type": "EntityType", "extends": ["Ghost"]}],
        }
        fresh = KnowledgeFactStore(str(tmp_path / "uo8_ossie_parent.db"))
        try:
            result = ossie_official.importOssieOntology(
                fresh, doc, tenantId="default", apply=True)
            assert result["accepted"] is False
            assert any("Ghost" in str(f.get("finding")) for f in result["preflight"])
            assert OntologyTermRegistry(fresh).term("Child") is None
        finally:
            fresh.close()


class TestNativeOssieDefinitionRoundTrip:
    def testDefinitionExportAndImportRoundTrip(self, store, tmp_path):
        _seed(store)
        doc = exportOssie(store, "default")
        order = [t for t in doc["semantic_layer"]["terms"] if t["id"] == "Order"][0]
        assert order["description"] == "客户购买请求", "definition 必须进 description"

        fresh = KnowledgeFactStore(str(tmp_path / "uo8_native_ossie.db"))
        try:
            result = importOssie(fresh, doc, tenantId="default", apply=True)
            assert result["accepted"] is True
            restored = OntologyTermRegistry(fresh).term("Order")
            assert restored["definition"] == "客户购买请求"
        finally:
            fresh.close()


class TestOssieOfficialRest:
    def testExportOfficialProfile(self, client, store):
        _seed(store)
        resp = client.get(PREFIX + "/ontology/export.ossie.yaml?profile=ossie")
        assert resp.status_code == 200
        doc = yaml.safe_load(resp.text)
        assert doc["version"] == ossie_official.OSSIE_ONTOLOGY_SPEC_VERSION
        assert any(c["name"] == "Order" for c in doc["concepts"])

    def testImportAutoDetectsOfficialDocument(self, client, store, tmp_path):
        _seed(store)
        doc = ossie_official.exportOssieOntology(store, "default")
        payload = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)

        dry = client.post(PREFIX + "/ontology/import-ossie",
                          json={"document": payload, "apply": False})
        assert dry.status_code == 200
        data = dry.json()["data"]
        assert data["accepted"] is False
        assert data["dry_run"] is True
        assert data.get("documentKind") == "ossie_ontology"

        applied = client.post(PREFIX + "/ontology/import-ossie",
                              json={"document": payload, "apply": True})
        assert applied.status_code == 200
        assert applied.json()["data"]["accepted"] is True
