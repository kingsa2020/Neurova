# -*- coding: utf-8 -*-
"""UO-8：公开词汇表 / 稳定公共 IRI / OpenAPI-MCP 契约版本判据。

- 公共词汇表确定性（两次逐字一致）、版本化 IRI、摘要可复算；
- 词汇表覆盖 Turtle 投影谓词闭集（导出面出现什么，词表就声明什么）；
- 契约描述符发布 API/MCP 版本、导出/导入格式与标准兼容层版本；
- MCP 两个 server 的版本号取自契约单源（不各自硬编码）；
- REST 读面登录可读（viewer 可拿）且响应头带版本与摘要。
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import contract, vocabulary
from neurova.knowledge.ontology.turtle import PROJECTION_PREDICATES, parseTurtle

ADMIN = {"user_id": "9", "username": "admin", "role": "admin", "tenant_id": "default"}
VIEWER = {"user_id": "5", "username": "viewer", "role": "viewer", "tenant_id": "default"}
PREFIX = "/v1/knowledge"


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = KnowledgeFactStore(str(tmp_path / "uo8_vocabulary.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s
    )
    yield s
    s.close()


@pytest.fixture
def client(store):
    from neurova.api.endpoints import knowledge_ontology

    app = FastAPI()
    app.include_router(knowledge_ontology.router, prefix=PREFIX)
    app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
        lambda: dict(ADMIN)
    return TestClient(app)


class TestPublicVocabulary:
    def testDeterministicAndVersioned(self):
        first = vocabulary.buildVocabulary()
        second = vocabulary.buildVocabulary()
        assert first == second, "词汇表构建必须确定"
        assert first["format"] == vocabulary.VOCABULARY_FORMAT
        assert first["version"] == vocabulary.VOCABULARY_VERSION
        assert first["iri"].endswith("/%s/vocabulary" % vocabulary.VOCABULARY_VERSION)

        ttl1 = vocabulary.renderVocabularyTurtle()
        ttl2 = vocabulary.renderVocabularyTurtle()
        assert ttl1 == ttl2, "Turtle 渲染必须逐字确定"
        assert "@prefix kbg: <https://neurova.local/knowledge/>" in ttl1
        assert "owl:versionInfo" in ttl1
        assert vocabulary.vocabularyDigest() in ttl1
        assert parseTurtle(ttl1), "自家 Turtle 解析器必须能读回词汇表"

        asJson = json.loads(vocabulary.renderVocabularyJson())
        assert asJson["version"] == vocabulary.VOCABULARY_VERSION
        assert asJson["digest"] == vocabulary.vocabularyDigest()

    def testCoversProjectionPredicateClosedSet(self):
        rendered = vocabulary.renderVocabularyTurtle()
        properties = {row["iri"] for row in vocabulary.buildVocabulary()["properties"]}
        for predicate in PROJECTION_PREDICATES:
            iri = "kbg:%s" % predicate
            assert iri in rendered, "投影谓词 %s 必须进词汇表" % predicate
            assert iri in properties

    def testClassesIncludeCoreTypeHierarchy(self):
        doc = vocabulary.buildVocabulary()
        classes = {row["iri"]: row for row in doc["classes"]}
        assert {"kbg:Term", "kbg:Concept", "kbg:Relation", "kbg:Property"} <= set(classes)
        assert classes["kbg:Concept"]["parent"] == "kbg:Term"
        assert classes["kbg:Relation"]["parent"] == "kbg:Term"
        assert classes["kbg:Property"]["parent"] == "kbg:Term"

    def testNamespaceRegistrySharedWithIriPolicy(self):
        from neurova.knowledge.ontology.term_registry import NAMESPACE_REGISTRY

        doc = vocabulary.buildVocabulary()
        for prefix, base in NAMESPACE_REGISTRY.items():
            assert doc["prefixes"][prefix] == base
        assert doc["prefixes"]["kbg"] == vocabulary.PUBLIC_NAMESPACE


class TestContractDescriptor:
    def testPublishesApiMcpVocabularyAndFormats(self):
        doc = contract.buildOntologyContract()
        assert doc["format"] == contract.ONTOLOGY_CONTRACT_FORMAT
        assert doc["contractVersion"] == contract.ONTOLOGY_CONTRACT_VERSION

        vocabBlock = doc["vocabulary"]
        assert vocabBlock["version"] == vocabulary.VOCABULARY_VERSION
        assert vocabBlock["digest"] == vocabulary.vocabularyDigest()
        assert vocabBlock["namespace"] == vocabulary.PUBLIC_NAMESPACE
        assert vocabBlock["endpoint"].startswith("/api/v1/knowledge/ontology/vocabulary")

        assert doc["api"]["openapi"].startswith("3.")
        assert doc["api"]["contractVersion"] == contract.ONTOLOGY_API_CONTRACT_VERSION
        assert doc["mcp"]["contractVersion"] == contract.ONTOLOGY_MCP_CONTRACT_VERSION
        serverNames = {s["name"]: s["version"] for s in doc["mcp"]["servers"]}
        assert serverNames[contract.MCP_ONTOLOGY_SERVER_NAME] == \
            contract.ONTOLOGY_MCP_CONTRACT_VERSION
        assert serverNames[contract.MCP_AGENT_TOOLS_SERVER_NAME] == \
            contract.ONTOLOGY_MCP_CONTRACT_VERSION

        assert doc["exportFormats"] == list(contract.EXPORT_FORMATS)
        assert "rdf_xml" in doc["importFormats"]
        assert "ossie" in doc["importFormats"]
        assert "okf" in doc["importFormats"]

        from neurova.knowledge.ontology import okf, ossie_official

        assert doc["standards"]["ossie"]["specVersion"] == \
            ossie_official.OSSIE_ONTOLOGY_SPEC_VERSION
        assert doc["standards"]["okf"]["version"] == okf.OKF_VERSION

    def testMcpServersTakeVersionFromSingleSource(self):
        from neurova import mcp_agent_tools_server, mcp_ontology_server

        assert mcp_ontology_server._SERVER.version == contract.ONTOLOGY_MCP_CONTRACT_VERSION
        assert mcp_agent_tools_server._SERVER.version == contract.ONTOLOGY_MCP_CONTRACT_VERSION
        assert mcp_ontology_server._SERVER.name == contract.MCP_ONTOLOGY_SERVER_NAME
        assert mcp_agent_tools_server._SERVER.name == contract.MCP_AGENT_TOOLS_SERVER_NAME

    def testCliExportFormatsReuseContractSingleSource(self):
        from neurova.knowledge.ontology import cli

        assert cli.EXPORT_FORMATS == contract.EXPORT_FORMATS


class TestCliVocabulary:
    def testTurtleAndJsonOutput(self, capsys):
        from neurova.knowledge.ontology import cli

        rc = cli.main(["vocabulary", "--format", "turtle"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "@prefix kbg:" in out
        assert vocabulary.vocabularyDigest() in out

        rc = cli.main(["vocabulary", "--format", "json"])
        out = capsys.readouterr().out
        assert rc == 0
        doc = json.loads(out)
        assert doc["version"] == vocabulary.VOCABULARY_VERSION


class TestVocabularyAndContractRoutes:
    def testVocabularyTurtleAndJsonReadableByViewer(self, client):
        client.app.dependency_overrides[
            knowledge_auth.get_current_user_or_service] = lambda: dict(VIEWER)

        ttl = client.get(PREFIX + "/ontology/vocabulary?format=turtle")
        assert ttl.status_code == 200
        assert ttl.headers["content-type"].startswith("text/turtle")
        assert ttl.headers["x-vocabulary-version"] == vocabulary.VOCABULARY_VERSION
        assert ttl.headers["x-vocabulary-digest"] == vocabulary.vocabularyDigest()
        assert "@prefix kbg:" in ttl.text

        asJson = client.get(PREFIX + "/ontology/vocabulary?format=json")
        assert asJson.status_code == 200
        assert asJson.json()["version"] == vocabulary.VOCABULARY_VERSION

    def testVocabularyRejectsUnknownFormat(self, client):
        resp = client.get(PREFIX + "/ontology/vocabulary?format=xml")
        assert resp.status_code == 422

    def testContractRouteReadsDescriptor(self, client):
        resp = client.get(PREFIX + "/ontology/contract")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["contractVersion"] == contract.ONTOLOGY_CONTRACT_VERSION
        assert data["vocabulary"]["digest"] == vocabulary.vocabularyDigest()
