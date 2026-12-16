# -*- coding: utf-8 -*-
"""AK-3 查询无结果时的松弛阶梯（GEN 父链 / SIB 兄弟，只读）。

判据来源：docs/04-plans/2026-12-16-reference-ak-ontology-query-enhancement-plan.md §3.4。
- 精确命中时不松弛；0 行且显式调用才产出 GEN/SIB 步骤，每步带改写项/相似度/hit；
- 相似度确定性阶梯（exact 1.0 / GEN 1/(1+k) / SIB 0.5）；步骤序稳定；
- 未知术语显式 ValueError；租户/agent 隔离；零写入；
- factsByPredicate 与 searchableFacts 同条件过滤逐行对拍（单一事实源）；
- REST POST /ontology/query/relaxed 与 MCP ontology_relax_query 薄壳同源。
"""

from __future__ import annotations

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
        {"termId": "top_relation", "kind": "relation", "label": "顶层关系"},
        {"termId": "related_to", "kind": "relation", "label": "相关于",
         "parentTermId": "top_relation"},
        {"termId": "has_status", "kind": "relation", "label": "有状态",
         "parentTermId": "related_to"},
        {"termId": "has_state", "kind": "relation", "label": "有阶段",
         "parentTermId": "related_to"},
    ])
    gate = productionAdmissionGate(s)
    for subject, predicate, obj in (
            ("甲", "related_to", "父关系对象"),
            ("甲", "has_state", "兄弟关系对象"),
            ("乙", "has_status", "精确命中对象"),
            ("乙", "is_a", "CriticalOrder")):
        content = "%s %s %s" % (subject, predicate, obj)
        gate.admit(AdmissionRequest(
            agentId="default", subjectLabel=subject, predicateTermId=predicate,
            objectTerm=obj, content=content, assertions=_assertion(content)))
    try:
        reg.assignSubjectType(s.resolveSubjectKey("default", "乙"), "CriticalOrder")
    except Exception:  # noqa: BLE001 - 类型挂接失败不挡住后续谓词查询断言
        pass
    yield s, reg
    s.close()


def _rowsObjects(result):
    return [r.get("object_term") for r in result.get("rows", [])]


class TestFactsByPredicateOracle:
    def test_factsByPredicateMatchesSearchableFactsFilter(self, kb):
        s, _reg = kb
        oracle = [r for r in s.searchableFacts(agentId="default", tenantId="default")
                  if r.get("predicate_term_id") == "has_status"
                  and r.get("record_kind") == "triple"]
        got = s.factsByPredicate("default", "has_status", tenantId="default")
        assert {r["fact_id"] for r in got} == {r["fact_id"] for r in oracle}
        assert {r["object_term"] for r in got} == {r["object_term"] for r in oracle}


class TestRelaxFactQuery:
    def test_exactHitsDoNotRelax(self, kb):
        from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

        s, _reg = kb
        res = relaxFactQuery(s, agentId="default", tenantId="default",
                             predicateTermId="has_status", subjectKey=(
                                 s.resolveSubjectKey("default", "乙")))
        assert res["exact"]["count"] == 1
        assert "精确命中对象" in _rowsObjects(res["exact"])
        assert res["relaxed"] == []
        assert res["relaxed_applied"] is False

    def test_emptyExactReturnsGenAndSibSteps(self, kb):
        from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

        s, _reg = kb
        res = relaxFactQuery(s, agentId="default", tenantId="default",
                             predicateTermId="has_status", subjectKey=(
                                 s.resolveSubjectKey("default", "甲")))
        assert res["exact"]["count"] == 0
        steps = res["relaxed"]
        gen = [x for x in steps if x["kind"] == "GEN"]
        sib = [x for x in steps if x["kind"] == "SIB"]
        assert any(x["to"] == "related_to" and x["similarity"] == 0.5
                   and x["hit"] is True and "父关系对象" in _rowsObjects(x)
                   for x in gen), steps
        assert any(x["to"] == "has_state" and x["similarity"] == 0.5
                   and x["hit"] is True and "兄弟关系对象" in _rowsObjects(x)
                   for x in sib), steps
        assert res["relaxed_applied"] is True

    def test_conceptRelaxationGenToParent(self, kb):
        from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

        s, _reg = kb
        # 乙 的类型是 CriticalOrder；按 Order 精确查（只認 type_term_id 精确）为空，
        # GEN 沿父链 HighRiskOrder → Order 找到乙 的事实。
        res = relaxFactQuery(s, agentId="default", tenantId="default",
                             conceptTermId="Order")
        assert res["exact"]["count"] == 0
        gen = [x for x in res["relaxed"] if x["kind"] == "GEN"]
        assert any(x["to"] == "CriticalOrder" for x in gen) or any(
            x["to"] in ("HighRiskOrder", "Order") for x in gen)
        # 直接按 CriticalOrder 精确查能命中
        exact = relaxFactQuery(s, agentId="default", tenantId="default",
                               conceptTermId="CriticalOrder")
        assert exact["exact"]["count"] >= 1

    def test_unknownTermRejected(self, kb):
        from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

        s, _reg = kb
        with pytest.raises(ValueError, match="术语未登记"):
            relaxFactQuery(s, agentId="default", tenantId="default",
                           predicateTermId="no_such_relation")
        with pytest.raises(ValueError, match="至少一个"):
            relaxFactQuery(s, agentId="default", tenantId="default")

    def test_stepsDeterministicAndOrdered(self, kb):
        from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

        s, _reg = kb
        key = s.resolveSubjectKey("default", "甲")
        a = relaxFactQuery(s, agentId="default", tenantId="default",
                           predicateTermId="has_status", subjectKey=key)
        b = relaxFactQuery(s, agentId="default", tenantId="default",
                           predicateTermId="has_status", subjectKey=key)
        assert json.dumps(a, sort_keys=True, ensure_ascii=False) == \
            json.dumps(b, sort_keys=True, ensure_ascii=False)
        steps = a["relaxed"]
        assert [x["step"] for x in steps] == list(range(1, len(steps) + 1))
        kindOrder = [x["kind"] for x in steps]
        assert kindOrder == sorted(kindOrder, key=lambda k: 0 if k == "GEN" else 1)

    def test_maxStepsCap(self, kb):
        from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

        s, _reg = kb
        key = s.resolveSubjectKey("default", "甲")
        res = relaxFactQuery(s, agentId="default", tenantId="default",
                             predicateTermId="has_status", subjectKey=key,
                             maxSteps=1)
        gen = [x for x in res["relaxed"] if x["kind"] == "GEN"]
        assert len(gen) <= 1 and gen[0]["to"] == "related_to"

    def test_tenantAndAgentIsolation(self, kb):
        from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

        s, _reg = kb
        key = s.resolveSubjectKey("default", "甲")
        # 术语按租户分区：t2 未登记 has_status，显式拒绝而不是跨租户借用术语
        with pytest.raises(ValueError, match="术语未登记"):
            relaxFactQuery(s, agentId="default", tenantId="t2",
                           predicateTermId="has_status", subjectKey=key)
        otherAgent = relaxFactQuery(s, agentId="someone", tenantId="default",
                                    predicateTermId="has_status", subjectKey=key)
        assert otherAgent["exact"]["count"] == 0
        assert all(x["count"] == 0 for x in otherAgent["relaxed"])

    def test_zeroWrites(self, kb):
        from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

        s, _reg = kb
        beforeFacts = s.factCount()
        beforeSubjects = s.listSubjects("default", tenantId="default")
        relaxFactQuery(s, agentId="default", tenantId="default",
                       predicateTermId="has_status",
                       subjectKey=s.resolveSubjectKey("default", "甲"))
        assert s.factCount() == beforeFacts
        assert len(s.listSubjects("default", tenantId="default")) == len(beforeSubjects)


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


class TestRelaxedRest:
    def test_relaxedEndpointReturnsSteps(self, restClient, kb):
        s, _reg = kb
        key = s.resolveSubjectKey("default", "甲")
        resp = restClient.post("/v1/knowledge/ontology/query/relaxed", json={
            "predicate_term_id": "has_status", "subject_key": key, "max_steps": 1})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["exact"]["count"] == 0
        assert data["relaxed"], data
        assert any(x["kind"] == "GEN" and x["to"] == "related_to"
                   for x in data["relaxed"])

    def test_relaxedEndpointUnknownTerm400(self, restClient):
        resp = restClient.post("/v1/knowledge/ontology/query/relaxed", json={
            "predicate_term_id": "nope_relation"})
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


class TestRelaxedMcp:
    @pytest.mark.asyncio
    async def test_mcp_tool_registered_and_returns_steps(self, mcp_app, kb):
        s, _reg = kb
        key = s.resolveSubjectKey("default", "甲")
        async with mcp_app["lifespan"](mcp_app["asgi"]):
            async with _mcpSession(mcp_app["asgi"], mcp_app["token"]) as session:
                tools = await session.list_tools()
                assert any(t.name == "ontology_relax_query" for t in tools.tools)
                res = await session.call_tool("ontology_relax_query", {
                    "predicate_term_id": "has_status", "subject_key": key,
                    "max_steps": 1})
                payload = json.loads(res.content[0].text)
                assert payload["exact"]["count"] == 0
                assert any(x["kind"] == "GEN" for x in payload["relaxed"])
