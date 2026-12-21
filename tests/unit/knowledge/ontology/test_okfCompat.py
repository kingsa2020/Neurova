# -*- coding: utf-8 -*-
"""UO-8：Open Knowledge Format (OKF) v0.2 兼容层判据。

- 导出为 OKF bundle：根 index.md 带 okf_version、每个术语/规则一个 Markdown 概念文件
  （YAML frontmatter 非空 type + 标准推荐字段 + neurova 扩展窗）；
- 合规校验按 OKF v0.2 §11：概念文件须有可解析 frontmatter 且 type 非空；
  保留文件名 index.md/log.md 结构校验；未知 type/额外键不得被拒；
- 导出确定性（无时间戳/随机量）；导入走既有本体流水线（缺省 dry-run，apply 成版）；
- 非本体概念（外部 OKF 文档）如实跳过并计数，不臆造术语；
- REST：导出登录可读、导入仅管理员且缺省 dry-run。
"""

from __future__ import annotations

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import okf
from neurova.knowledge.ontology.pipeline import OntologyPipeline
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

ADMIN = {"user_id": "9", "username": "admin", "role": "admin", "tenant_id": "default"}
VIEWER = {"user_id": "5", "username": "viewer", "role": "viewer", "tenant_id": "default"}
PREFIX = "/v1/knowledge"


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = KnowledgeFactStore(str(tmp_path / "uo8_okf.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s
    )
    yield s
    s.close()


@pytest.fixture
def client(store):
    from neurova.api.endpoints import knowledge_okf

    app = FastAPI()
    app.include_router(knowledge_okf.router, prefix=PREFIX)
    app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
        lambda: dict(ADMIN)
    return TestClient(app)


def _seed(store):
    registry = OntologyTermRegistry(store)
    registry.register("Order", "concept", label="订单",
                      definition="客户购买请求", aliases=["采购单"])
    registry.register("OrderLine", "concept", label="订单明细", parentTermId="Order",
                      definition="订单内的商品行")
    registry.register("amount", "property", label="金额", datatype="number")
    registry.register("hasItem", "relation", label="有明细", definition="订单包含明细",
                      domain=["Order"], rangeTerms=["OrderLine"], cardinality=1)
    OntologyPipeline(store).run(
        agentId="default", tenantId="default",
        termUpserts=[], factCandidates=[],
        ruleRegistrations=[{
            "ruleId": "order_has_line",
            "headPredicate": "order_detail",
            "body": [{"atom": "hasItem", "subject": "X", "object": "Y"}],
        }],
        createdBy="9", reason="OKF 夹具")
    return registry


class TestOkfExport:
    def testBundleHasIndexAndConceptDocuments(self, store):
        _seed(store)
        bundle = okf.exportOkfBundle(store, "default")

        assert "index.md" in bundle
        indexText = bundle["index.md"]
        assert indexText.startswith("---\n")
        frontmatter, _body = okf.parseOkfDocument(indexText)
        assert frontmatter.get("okf_version") == okf.OKF_VERSION

        orderPath = okf.conceptPath("terms", "Order")
        assert orderPath in bundle
        orderText = bundle[orderPath]
        orderFm, orderBody = okf.parseOkfDocument(orderText)
        assert orderFm["type"], "每个概念必须有非空 type"
        assert orderFm["title"] == "订单"
        assert orderFm["description"] == "客户购买请求"
        assert orderFm["resource"].endswith("/Order")
        assert "采购单" in (orderFm.get("tags") or [])
        assert orderFm["neurova"]["term_id"] == "Order"
        assert orderFm["neurova"]["kind"] == "concept"
        assert "# 订单" in orderBody or "客户购买请求" in orderBody

        lineFm, _lineBody = okf.parseOkfDocument(bundle[okf.conceptPath("terms", "OrderLine")])
        assert lineFm["neurova"]["parent_term_id"] == "Order"

        rulePath = okf.conceptPath("rules", "order_has_line")
        assert rulePath in bundle
        ruleFm, _ = okf.parseOkfDocument(bundle[rulePath])
        assert ruleFm["neurova"]["rule_id"] == "order_has_line"
        assert ruleFm["neurova"]["head_predicate"] == "order_detail"

    def testLinksBetweenConceptsUseRelativeMarkdownLinks(self, store):
        _seed(store)
        bundle = okf.exportOkfBundle(store, "default")
        _fm, body = okf.parseOkfDocument(bundle[okf.conceptPath("terms", "OrderLine")])
        assert "](../terms/Order.md)" in body, "父类链应生成相对 Markdown 链接"

    def testExportDeterministic(self, store):
        _seed(store)
        first = okf.exportOkfBundle(store, "default")
        second = okf.exportOkfBundle(store, "default")
        assert first == second, "同一库两次导出必须逐字一致（无时间戳/无随机量）"


class TestOkfValidation:
    def testExportedBundleIsConformant(self, store):
        _seed(store)
        bundle = okf.exportOkfBundle(store, "default")
        report = okf.validateOkfBundle(bundle)
        assert report["conformant"] is True
        assert report["findings"] == []
        assert report["okfVersion"] == okf.OKF_VERSION
        assert report["conceptCount"] >= 4

    def testUnknownTypeAndExtraKeysDoNotFailConformance(self, store):
        bundle = okf.exportOkfBundle(store, "default")
        bundle["terms/ExtTable.md"] = (
            "---\ntype: BigQuery Table\ntitle: 外部表\nextra_key: 1\n---\n\n# 外部表\n"
        )
        report = okf.validateOkfBundle(bundle)
        assert report["conformant"] is True

    def testMissingFrontmatterAndMissingTypeAreFindings(self, store):
        bundle = okf.exportOkfBundle(store, "default")
        bundle["terms/Broken.md"] = "# 没有 frontmatter\n"
        bundle["terms/NoType.md"] = "---\ntitle: 只有标题\n---\n\n正文\n"
        report = okf.validateOkfBundle(bundle)
        assert report["conformant"] is False
        paths = {f["path"]: f["message"] for f in report["findings"]}
        assert "terms/Broken.md" in paths
        assert "frontmatter" in paths["terms/Broken.md"].lower()
        assert "terms/NoType.md" in paths
        assert "type" in paths["terms/NoType.md"]

    def testReservedFilesStructureChecked(self, store):
        bundle = okf.exportOkfBundle(store, "default")
        bundle["index.md"] = "---\nokf_version: \"0.2\"\nextra: 1\n---\n\n# Index\n"
        bundle["log.md"] = "# Log\n\n## not-a-date\n* entry\n"
        report = okf.validateOkfBundle(bundle)
        assert report["conformant"] is False
        messages = " | ".join(f["message"] for f in report["findings"])
        assert "index.md" in messages
        assert "log.md" in messages


class TestOkfImport:
    def testRoundTripDryRunThenApply(self, store, tmp_path):
        _seed(store)
        bundle = okf.exportOkfBundle(store, "default")

        fresh = KnowledgeFactStore(str(tmp_path / "uo8_okf_target.db"))
        try:
            dry = okf.importOkfBundle(fresh, bundle, tenantId="default", apply=False)
            assert dry["accepted"] is False
            assert dry["dry_run"] is True
            assert dry["preflight"] == []
            assert dry["terms"] >= 4
            assert OntologyTermRegistry(fresh).term("Order") is None

            applied = okf.importOkfBundle(
                fresh, bundle, tenantId="default", apply=True,
                createdBy="9", reason="UO-8 OKF 往返")
            assert applied["accepted"] is True
            assert applied["baselineId"]

            registry = OntologyTermRegistry(fresh)
            order = registry.term("Order")
            assert order["definition"] == "客户购买请求"
            assert order["aliases"] == ["采购单"]
            line = registry.term("OrderLine")
            assert line["parent_term_id"] == "Order"
            hasItem = registry.term("hasItem")
            assert hasItem["domain_terms"] == ["Order"]
            assert hasItem["range_terms"] == ["OrderLine"]
            assert hasItem["cardinality"] == 1
            assert ForwardChainingEngine(fresh).rule("order_has_line") is not None
        finally:
            fresh.close()

    def testNonOntologyConceptsSkippedHonestly(self, store, tmp_path):
        _seed(store)
        bundle = okf.exportOkfBundle(store, "default")
        bundle["terms/ExtTable.md"] = (
            "---\ntype: BigQuery Table\ntitle: 外部表\n---\n\n# 外部表\n"
        )
        fresh = KnowledgeFactStore(str(tmp_path / "uo8_okf_skip.db"))
        try:
            result = okf.importOkfBundle(fresh, bundle, tenantId="default", apply=False)
            assert result["accepted"] is False
            assert result["skipped"] == 1
        finally:
            fresh.close()

    def testNonConformantBundleRefused(self, store):
        bundle = okf.exportOkfBundle(store, "default")
        bundle["terms/Broken.md"] = "# 没有 frontmatter\n"
        with pytest.raises(ValueError, match="OKF"):
            okf.importOkfBundle(store, bundle, tenantId="default", apply=False)


class TestOkfRest:
    def testExportReadableByViewer(self, client, store):
        _seed(store)
        client.app.dependency_overrides[
            knowledge_auth.get_current_user_or_service] = lambda: dict(VIEWER)
        resp = client.get(PREFIX + "/ontology/export.okf")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["okf_version"] == okf.OKF_VERSION
        assert "index.md" in data["files"]

    def testImportAdminOnlyAndDryRunDefault(self, client, store):
        _seed(store)
        files = okf.exportOkfBundle(store, "default")

        client.app.dependency_overrides[
            knowledge_auth.get_current_user_or_service] = lambda: dict(VIEWER)
        forbidden = client.post(PREFIX + "/ontology/import-okf",
                                json={"bundle": files, "apply": False})
        assert forbidden.status_code == 403

        client.app.dependency_overrides[
            knowledge_auth.get_current_user_or_service] = lambda: dict(ADMIN)
        dry = client.post(PREFIX + "/ontology/import-okf",
                          json={"bundle": files, "apply": False})
        assert dry.status_code == 200
        assert dry.json()["data"]["accepted"] is False

        applied = client.post(PREFIX + "/ontology/import-okf",
                              json={"bundle": files, "apply": True})
        assert applied.status_code == 200
        assert applied.json()["data"]["accepted"] is True

    def testImportRejectsMalformedBody(self, client):
        resp = client.post(PREFIX + "/ontology/import-okf",
                           json={"bundle": "not-a-dict"})
        assert resp.status_code == 400
