# -*- coding: utf-8 -*-
"""AK-1 查询期本体感知校验与诊断（只读、默认不改行为）。

判据来源：docs/04-plans/2026-12-16-reference-ak-ontology-query-enhancement-plan.md §3.2。
- 未知术语 → warning + 近似建议；谓词/类型位类别错位 → error；
- 标准词汇与投影结构谓词不误报；主体位/其它宾语位不判；
- 底层 runSparqlQuery 默认不改变返回键集；REST/MCP 仅增 diagnostics 字段；
- strict 仅对 error 级拒绝；租户隔离；缓存命中不污染缓存对象。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import sparql_query
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

NS = "PREFIX kbg: <https://neurova.local/knowledge/>"
RDF = "PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>"
RDFS = "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>"


@pytest.fixture
def kb(tmp_path, monkeypatch):
    s = KnowledgeFactStore(str(tmp_path / "kb.db"))
    reg = OntologyTermRegistry(s)
    reg.register("device", "concept", label="设备")
    reg.register("linked", "relation", label="连接")
    reg.register("reachable", "relation", label="可达")
    gate = productionAdmissionGate(s)
    content = "设备A is_a device"
    gate.admit(AdmissionRequest(
        agentId="default", subjectLabel="设备A", predicateTermId="is_a",
        objectTerm="device", content=content,
        assertions=[{"actorType": "pipeline", "actorId": "unit",
                     "mediumRef": "unit:test", "statementText": content}]))
    yield s, reg
    s.close()


def _run(kb, query, tenantId="default", **kwargs):
    s, _reg = kb
    return sparql_query.runSparqlQuery(
        s, query, agentId="default", tenantId=tenantId, **kwargs)


class TestUnknownTerms:
    def test_unknownPredicateReturnsWarningWithSuggestion(self, kb):
        query = NS + " SELECT ?o WHERE { ?s kbg:lienked ?o } LIMIT 5"
        plain = _run(kb, query)
        assert plain["row_count"] == 0 and "diagnostics" not in plain
        res = _run(kb, query, diagnostics=True)
        diag = res["diagnostics"]
        assert diag["healthy"] is False
        finding = next(f for f in diag["findings"]
                       if f["level"] == "warning" and f["code"] == "unregistered_term"
                       and f["term"] == "lienked")
        assert any(s["term_id"] == "linked" for s in finding["suggestions"])

    def test_unknownClassTypeReturnsWarning(self, kb):
        query = (RDF + NS + " SELECT ?s WHERE { ?s rdf:type kbg:devce }")
        res = _run(kb, query, diagnostics=True)
        findings = res["diagnostics"]["findings"]
        assert any(f["level"] == "warning" and f["term"] == "devce"
                   and any(s["term_id"] == "device" for s in f["suggestions"])
                   for f in findings)

    def test_unknownSubClassObjectReturnsWarning(self, kb):
        query = (RDFS + NS + " SELECT ?x WHERE { kbg:device rdfs:subClassOf ?x }")
        res = _run(kb, query, diagnostics=True)
        # 变量宾语不判；换成具体未登记 IRI 才告警
        assert res["diagnostics"]["findings"] == []
        query2 = (RDFS + NS + " SELECT ?x WHERE { kbg:device rdfs:subClassOf kbg:parent_xyz }")
        res2 = _run(kb, query2, diagnostics=True)
        assert any(f["term"] == "parent_xyz" for f in res2["diagnostics"]["findings"])


class TestKindMismatch:
    def test_relationInTypePositionIsError(self, kb):
        query = (RDF + NS + " SELECT ?s WHERE { ?s rdf:type kbg:linked }")
        res = _run(kb, query, diagnostics=True)
        assert any(f["level"] == "error" and f["code"] == "kind_mismatch"
                   and f["term"] == "linked" for f in res["diagnostics"]["findings"])

    def test_conceptInPredicatePositionIsError(self, kb):
        query = NS + " SELECT ?o WHERE { ?s kbg:device ?o }"
        res = _run(kb, query, diagnostics=True)
        assert any(f["level"] == "error" and f["code"] == "kind_mismatch"
                   and f["term"] == "device" for f in res["diagnostics"]["findings"])


class TestNoFalsePositives:
    def test_standardVocabAndProjectionPredicatesNoFindings(self, kb):
        query = (RDF + RDFS + NS + " SELECT ?id ?p WHERE {"
                 " ?t kbg:termId ?id . ?t kbg:kind ?k ."
                 " ?c rdfs:subClassOf ?p . ?s rdf:type kbg:device . } LIMIT 5")
        res = _run(kb, query, diagnostics=True)
        assert res["diagnostics"]["findings"] == []
        assert res["diagnostics"]["healthy"] is True

    def test_knownTermsHealthy(self, kb):
        query = (NS + " SELECT ?s WHERE { ?s <https://neurova.local/knowledge/linked> ?o } LIMIT 5")
        res = _run(kb, query, diagnostics=True)
        assert res["diagnostics"]["findings"] == []

    def test_defaultCallKeepsResultShape(self, kb):
        query = NS + " SELECT ?s WHERE { ?s ?p ?o } LIMIT 5"
        res = _run(kb, query)
        assert set(res.keys()) == {"variables", "rows", "row_count", "truncated"}


class TestTenantAndStrict:
    def test_tenantTermVisibilityInDiagnostics(self, tmp_path, monkeypatch):
        s = KnowledgeFactStore(str(tmp_path / "t.db"))
        try:
            reg = OntologyTermRegistry(s)
            reg.register("only_b", "concept", label="仅乙", tenantId="other")
            q = RDF + NS + " SELECT ?s WHERE { ?s rdf:type kbg:only_b }"
            res_default = sparql_query.runSparqlQuery(
                s, q, agentId="default", tenantId="default", diagnostics=True)
            assert any(f["term"] == "only_b"
                       for f in res_default["diagnostics"]["findings"]), res_default["diagnostics"]
            res_other = sparql_query.runSparqlQuery(
                s, q, agentId="default", tenantId="other", diagnostics=True)
            assert res_other["diagnostics"]["findings"] == []
        finally:
            s.close()

    def test_strictRejectsErrorButNotWarning(self, kb):
        warning_query = NS + " SELECT ?o WHERE { ?s kbg:lienked ?o }"
        res = _run(kb, warning_query, diagnostics=True, strict=True)
        assert res["diagnostics"]["findings"], "warning 不应被 strict 拒绝"
        error_query = (RDF + NS + " SELECT ?s WHERE { ?s rdf:type kbg:linked }")
        with pytest.raises(ValueError, match="本体校验|kind_mismatch|类别"):
            _run(kb, error_query, diagnostics=True, strict=True)


class TestCacheAndFallback:
    def test_cacheHitStillReturnsDiagnosticsAndCacheObjectImmutable(self, kb):
        query = NS + " SELECT ?o WHERE { ?s kbg:lienked ?o }"
        first = _run(kb, query, diagnostics=True)
        assert first["diagnostics"]["findings"]
        # 同查询不带诊断：命中缓存也必须是干净结果（诊断不写进缓存对象）
        second = _run(kb, query)
        assert "diagnostics" not in second
        third = _run(kb, query, diagnostics=True)
        assert third["diagnostics"]["findings"] == first["diagnostics"]["findings"]

    def test_rdflibMissingStillNotSupported(self, kb, monkeypatch):
        monkeypatch.setattr(sparql_query, "_rdflibAvailable", lambda: False)
        query = NS + " SELECT ?s WHERE { ?s ?p ?o }"
        with pytest.raises(sparql_query.SparqlNotSupported):
            _run(kb, query, diagnostics=True)
        from neurova.knowledge.ontology.query_checks import diagnoseSparqlQuery
        with pytest.raises(sparql_query.SparqlNotSupported):
            diagnoseSparqlQuery(kb[0], query, tenantId="default")


class TestProjectionPredicateSingleSource:
    def test_projectionPredicatesMatchSerializer(self, kb):
        from neurova.knowledge.ontology import turtle

        assert hasattr(turtle, "PROJECTION_PREDICATES"), "投影结构谓词必须单源常量"
        required = {
            "termId", "kind", "label", "parentTermId", "cardinality",
            "domainTerms", "rangeTerms", "rangeKinds", "disjointWith",
            "requiredProps", "aliases", "externalIris", "definition", "version",
            "ruleId", "headPredicate", "headSubjectVar", "body",
            "negatedPredicates", "stratificationLevel", "enabled",
        }
        assert required <= set(turtle.PROJECTION_PREDICATES)
        s, _reg = kb
        triples = turtle.parseTurtle(turtle.serializeAll(s))
        emittedPredicates = {p.split(":", 1)[1] for _s, p, _o in triples
                             if p.startswith("kbg:")}
        allowed = set(turtle.PROJECTION_PREDICATES) | {"device", "linked", "reachable", "is_a"}
        extra = emittedPredicates - allowed
        assert extra == set(), "投影发射谓词不在单源常量表：%s" % sorted(extra)


@pytest.fixture
def rest_client(kb, monkeypatch):
    from neurova.api.endpoints import knowledge_ontology_graph_io

    s, _reg = kb
    monkeypatch.setattr("neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s)
    app = FastAPI()
    app.include_router(knowledge_ontology_graph_io.router, prefix="/v1/knowledge")
    app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
        lambda: {"user_id": "1", "username": "admin", "role": "admin",
                 "tenant_id": "default"}
    return TestClient(app)


class TestRestDiagnostics:
    def test_sparql_endpoint_returns_diagnostics(self, rest_client):
        resp = rest_client.post(
            "/v1/knowledge/ontology/sparql",
            json={"query": NS + " SELECT ?o WHERE { ?s kbg:lienked ?o }"})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["row_count"] == 0
        findings = data["diagnostics"]["findings"]
        assert any(f["code"] == "unregistered_term" for f in findings)

    def test_sparql_endpoint_strict_rejects_error(self, rest_client):
        resp = rest_client.post(
            "/v1/knowledge/ontology/sparql",
            json={"query": RDF + NS + " SELECT ?s WHERE { ?s rdf:type kbg:linked }",
                  "strict": True})
        assert resp.status_code == 400


@pytest.fixture()
def mcp_app(kb, monkeypatch):
    s, _reg = kb
    token = "test-mcp-service-token"
    monkeypatch.setenv("NEUROVA_SERVICE_TOKEN", token)
    import neurova.mcp_ontology_server as mod

    monkeypatch.setattr(mod, "_store", lambda: s)
    from neurova.mcp_ontology_server import build_ontology_mcp_asgi

    asgi_entry, lifespan_cm = build_ontology_mcp_asgi()
    return {"asgi": asgi_entry, "lifespan": lifespan_cm, "token": token}


@asynccontextmanager
async def _mcpSession(app, token):
    headers = {"X-Service-Token": token}
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 9))
    http_client = httpx.AsyncClient(transport=transport, headers=headers,
                                    base_url="http://127.0.0.1:9")
    async with streamable_http_client("http://127.0.0.1:9/", http_client=http_client) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()
            yield session


class TestMcpDiagnostics:
    @pytest.mark.asyncio
    async def test_mcp_sparql_returns_diagnostics(self, mcp_app):
        async with mcp_app["lifespan"](mcp_app["asgi"]):
            async with _mcpSession(mcp_app["asgi"], mcp_app["token"]) as session:
                res = await session.call_tool(
                    "ontology_sparql",
                    {"query": NS + " SELECT ?o WHERE { ?s kbg:lienked ?o }"})
                payload = json.loads(res.content[0].text)
                assert payload["row_count"] == 0
                assert payload["diagnostics"]["findings"]
