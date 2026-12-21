# -*- coding: utf-8 -*-
"""UO-4：本体运营读数（使用/采纳/缺口队列/影响面建议）红灯测试。"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

PREFIX = "/v1/knowledge"
ADMIN = {"user_id": "admin", "username": "root", "role": "admin", "tenant_id": "default"}
USER = {"user_id": "u1", "username": "alice", "role": "user", "tenant_id": "default"}


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    yield s
    s.close()


def _register_terms(store):
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    registry = OntologyTermRegistry(store)
    registry.register("OrderStatus", "relation", label="订单状态", tenantId="default")
    registry.register("OrphanMetric", "concept", label="孤儿指标", tenantId="default")


def _seed_facts(store):
    _register_terms(store)
    subjectA = store.upsertSubject("agent-a", "客户甲")
    paid = store.upsertFact(
        "agent-a", subjectA, "OrderStatus", "paid", "订单 已支付",
        tenantId="default", category="finance", confidence=0.9,
    )
    subjectB = store.upsertSubject("agent-a", "客户乙")
    cancelled = store.upsertFact(
        "agent-a", subjectB, "OrderStatus", "cancelled", "订单 已取消",
        tenantId="default", category="hr", confidence=0.9,
    )
    other = store.upsertSubject("agent-a", "别的租户客户", tenantId="other")
    store.upsertFact(
        "agent-a", other, "OrderStatus", "paid", "订单 别的租户",
        tenantId="other", category="finance", confidence=0.9,
    )
    store.recordInjection([paid])
    store.recordInjection([paid])
    for _ in range(4):
        store.recordInjection([cancelled])
    store.recordAdoption(paid, "success")
    store.recordAdoption(cancelled, "failure")
    return paid, cancelled


class TestOperationsCore:
    def testAnswerabilityMissCaptureDefaultOffAndClustered(self, store, monkeypatch):
        from neurova.knowledge.ontology.answerability import assessAnswerability
        from neurova.knowledge.ontology.operations import (
            gapQueue,
            recordAnswerabilityMiss,
        )

        _register_terms(store)
        assessment = assessAnswerability(store, "订单 广告投放 竞品", tenantId="default")
        assert assessment["answerable"] is False
        monkeypatch.delenv("NEUROVA_KB_MISS_CAPTURE", raising=False)
        assert recordAnswerabilityMiss(
            store, "订单 广告投放 竞品", assessment,
            tenantId="default", agentId="default",
        ) is None
        assert gapQueue(store, tenantId="default", agentId="default") == []

        monkeypatch.setenv("NEUROVA_KB_MISS_CAPTURE", "1")
        first = recordAnswerabilityMiss(
            store, "订单 广告投放 竞品", assessment,
            tenantId="default", agentId="default",
        )
        second = recordAnswerabilityMiss(
            store, " 订单 广告投放 竞品 ", assessment,
            tenantId="default", agentId="default",
        )
        assert first and second
        queue = gapQueue(store, tenantId="default", agentId="default")
        assert len(queue) == 1
        entry = queue[0]
        assert entry["source"] == "answerability_miss"
        assert entry["occurrences"] == 2
        assert entry["avg_coverage"] == assessment["coverage"]
        missing = {m["entity"] for m in entry["missing_entities"]}
        assert {"广告投放", "竞品"} <= missing

    def testOperationsReadoutAggregatesAndSuggests(self, store, monkeypatch):
        from neurova.knowledge.ontology.answerability import assessAnswerability
        from neurova.knowledge.ontology.operations import (
            operationsReadout,
            recordAnswerabilityMiss,
        )

        paid, cancelled = _seed_facts(store)
        monkeypatch.setenv("NEUROVA_KB_MISS_CAPTURE", "1")
        assessment = assessAnswerability(store, "订单 广告投放 竞品", tenantId="default")
        recordAnswerabilityMiss(store, "订单 广告投放 竞品", assessment,
                                tenantId="default", agentId="agent-a")

        data = operationsReadout(store, tenantId="default", agentId="agent-a", limit=10)
        assert data["tenant_id"] == "default" and data["agent_id"] == "agent-a"
        usage = data["usage"]
        assert usage["fact_count"] == 2
        assert usage["outcome_success"] == 1 and usage["outcome_failure"] == 1
        assert usage["adoption_rate"] == 0.5

        byTerm = {row["term_id"]: row for row in data["by_term"]}
        status = byTerm["OrderStatus"]
        assert status["label"] == "订单状态"
        assert status["fact_count"] == 2
        assert status["injected_total"] == 6
        assert status["adoption_rate"] == 0.5

        byCategory = {row["category"]: row for row in data["by_category"]}
        assert byCategory["finance"]["injected_total"] == 2
        assert byCategory["hr"]["injected_total"] == 4

        assert data["top_facts"][0]["fact_id"] == cancelled
        assert data["gap_queue"] and data["gap_queue"][0]["occurrences"] == 1

        suggestions = data["suggestions"]
        gap = next(s for s in suggestions if s["kind"] == "high_frequency_gap")
        assert gap["target"] == "订单 广告投放 竞品"
        assert gap["impact_estimate"]["conversations"] == 1
        low = next(s for s in suggestions if s["kind"] == "low_adoption_fact")
        assert low["target"] == cancelled
        assert low["impact_estimate"]["injections"] == 4
        quality = [s for s in suggestions if s["kind"] == "quality_finding"]
        assert any(s["target"] == "OrphanMetric" for s in quality), quality

    def testUsageMetricsScopedByTenantAndAgent(self, store):
        _seed_facts(store)
        allMetrics = store.usageMetrics()
        assert allMetrics["fact_count"] == 3
        scoped = store.usageMetrics(tenantId="default", agentId="agent-a")
        assert scoped["fact_count"] == 2
        assert scoped["outcome_success"] == 1 and scoped["outcome_failure"] == 1
        other = store.usageMetrics(tenantId="other", agentId="agent-a")
        assert other["fact_count"] == 1
        assert store.usageMetrics(tenantId="default", agentId="missing")["fact_count"] == 0


class TestOperationsSurfaces:
    def _app(self, router):
        app = FastAPI()
        app.include_router(router, prefix=PREFIX)
        app.state_identity = dict(ADMIN)
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
            lambda: dict(app.state_identity)
        return app

    def testFoundationUsageIsAdminGatedAndScoped(self, store, monkeypatch):
        from neurova.api.endpoints import knowledge_core

        _seed_facts(store)
        monkeypatch.setattr(
            "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store)
        app = self._app(knowledge_core.router)
        client = TestClient(app)
        resp = client.get(PREFIX + "/foundation/usage", params={"agent_id": "agent-a"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["fact_count"] == 2

        app.state_identity = dict(USER)
        denied = client.get(PREFIX + "/foundation/usage")
        assert denied.status_code == 403, denied.text

    def testOperationsEndpointAdminOnly(self, store, monkeypatch):
        from neurova.api.endpoints import knowledge_observability

        _seed_facts(store)
        monkeypatch.setattr(
            "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store)
        app = self._app(knowledge_observability.router)
        client = TestClient(app)
        resp = client.get(PREFIX + "/ontology/operations", params={"agent_id": "agent-a"})
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["usage"]["fact_count"] == 2
        assert "by_term" in data and "gap_queue" in data and "suggestions" in data

        app.state_identity = dict(USER)
        denied = client.get(PREFIX + "/ontology/operations")
        assert denied.status_code == 403, denied.text

    def testAnswerabilityRestAndMcpHookRecordsMiss(self, store, monkeypatch):
        from neurova.api.endpoints import knowledge_observability
        from neurova.knowledge.ontology.operations import gapQueue

        _register_terms(store)
        monkeypatch.setenv("NEUROVA_KB_MISS_CAPTURE", "1")
        monkeypatch.setattr(
            "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store)
        app = self._app(knowledge_observability.router)
        client = TestClient(app)
        resp = client.post(PREFIX + "/ontology/answerability",
                           json={"question": "订单 广告投放 竞品"})
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["answerable"] is False
        assert data.get("miss_recorded") is True
        queue = gapQueue(store, tenantId="default", agentId="default")
        assert queue and queue[0]["occurrences"] == 1

        # MCP 同判据：ontology_answerability 也要落同一缺口队列
        monkeypatch.setenv("NEUROVA_SERVICE_TOKEN", "tok")
        import neurova.mcp_ontology_server as mod

        monkeypatch.setattr(mod, "_store", lambda: store)
        asgi, lifespan = mod.build_ontology_mcp_asgi()

        async def _mcpCall():
            transport = httpx.ASGITransport(app=asgi, client=("127.0.0.1", 9))
            async with httpx.AsyncClient(
                    transport=transport, headers={"X-Service-Token": "tok"},
                    base_url="http://127.0.0.1:9") as http:
                async with streamable_http_client(
                        "http://127.0.0.1:9/", http_client=http) as (r, w):
                    async with ClientSession(r, w) as session:
                        await session.initialize()
                        res = await session.call_tool(
                            "ontology_answerability",
                            {"question": "订单 广告投放 竞品"},
                        )
                        return json.loads(res.content[0].text)

        import asyncio

        async def _run():
            async with lifespan(asgi):
                return await _mcpCall()

        payload = asyncio.run(_run())
        assert payload.get("miss_recorded") is True
        queue = gapQueue(store, tenantId="default", agentId="default")
        assert queue[0]["occurrences"] == 2
