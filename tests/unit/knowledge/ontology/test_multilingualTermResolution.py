# -*- coding: utf-8 -*-
"""AK-4 多语言术语解析：labels/alt_labels 参与词形解析、按语言查询与导出 opt-in。

判据来源：docs/04-plans/2026-12-16-reference-ak-ontology-query-enhancement-plan.md §3.1。
- 默认 `lang=None` 旧顺序与旧输出逐位不变（零回归）；
- 显式语言标签/别名可被 findTermsBySurface / resolveRelationAlias /
  answerability / graph_walk / MCP ontology_query 消费；
- Turtle 导出默认逐字节不变，`emitMultilingual=True` 才发多语言字面量。
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.graph_walk import GraphFactWalker
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.answerability import assessAnswerability
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry
from neurova.knowledge.ontology.turtle import parseTurtle, serializeAll


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "kb.db"))
    yield s
    s.close()


@pytest.fixture
def registry(store):
    return OntologyTermRegistry(store)


def _assertion(text: str) -> list:
    return [{"actorType": "pipeline", "actorId": "unit",
             "mediumRef": "unit:test", "statementText": text}]


def _seedMultilingual(store: KnowledgeFactStore) -> OntologyTermRegistry:
    reg = OntologyTermRegistry(store)
    reg.register(
        "dingdan", "concept", label="订单",
        labels={"zh": "订单", "en": "Order"},
        altLabels={"zh": ["采购订单"], "en": ["purchase order"]},
    )
    reg.register(
        "has_status", "relation", label="有状态",
        labels={"zh": "有状态", "en": "has status"},
        altLabels={"en": ["status"]},
    )
    return reg


class TestFindTermsBySurface:
    def test_languageLabelAndAltLabelMatched(self, registry):
        _seedMultilingual(registry._store)
        hits = registry.findTermsBySurface("Order", tenantId="default", lang="en")
        assert hits, "英文 label 应命中术语"
        top = hits[0]
        assert top["term_id"] == "dingdan"
        assert top["matched_field"] == "labels"
        assert top["matched_lang"] == "en"

        alt = registry.findTermsBySurface(
            "purchase order", tenantId="default", lang="en")
        assert alt and alt[0]["term_id"] == "dingdan"
        assert alt[0]["matched_field"] == "alt_labels"

    def test_languageLabelOnlyMatchedWithoutLangToo(self, registry):
        """不传 lang 时多语言标签作为补集仍可命中（旧顺序优先，不夺既有命中）。"""
        _seedMultilingual(registry._store)
        hits = registry.findTermsBySurface("Order", tenantId="default")
        assert hits and hits[0]["term_id"] == "dingdan"
        assert hits[0]["matched_lang"] == "en"

    def test_kindFilterAndUnknownReturnsEmpty(self, registry):
        _seedMultilingual(registry._store)
        assert registry.findTermsBySurface(
            "Order", tenantId="default", kind="relation") == []
        assert registry.findTermsBySurface(
            "nothing_here_xyz", tenantId="default") == []

    def test_tenantIsolation(self, registry):
        _seedMultilingual(registry._store)
        assert registry.findTermsBySurface(
            "Order", tenantId="other_tenant", lang="en") == []


class TestResolveRelationAliasLang:
    def test_languageLabelResolvesRelation(self, registry):
        _seedMultilingual(registry._store)
        assert registry.resolveRelationAlias(
            "has status", tenantId="default", lang="en") == "has_status"
        # 不传 lang 时多语言标签作为旧顺序之后的兜底也必须命中
        assert registry.resolveRelationAlias(
            "has status", tenantId="default") == "has_status"
        assert registry.resolveRelationAlias(
            "status", tenantId="default", lang="en") == "has_status"

    def test_legacyAliasPriorityUnchanged(self, registry):
        registry.register("rel_a", "relation", label="甲关系", aliases=["旧名"])
        # 默认 lang=None 仍按旧优先级命中别名
        assert registry.resolveRelationAlias("旧名") == "rel_a"
        # 未命中仍诚实返回 None
        assert registry.resolveRelationAlias("完全不存在的关系词") is None


class TestAnswerabilityMultilingual:
    def test_english_question_covers_english_label(self, store):
        _seedMultilingual(store)
        result = assessAnswerability(store, "Order", tenantId="default")
        assert result["coverage"] == 1.0, result
        assert result["answerable"] is True

    def test_english_alt_label_covers(self, store):
        _seedMultilingual(store)
        # jieba 可能切词；空格分隔保证确定性分词
        result = assessAnswerability(store, "purchase order", tenantId="default")
        assert result["coverage"] > 0.0, result


class TestGraphWalkMultilingualAnchors:
    def test_english_label_anchors_concept_instances(self, store):
        reg = _seedMultilingual(store)
        gate = productionAdmissionGate(store)
        gate.admit(AdmissionRequest(
            agentId="default", subjectLabel="订单D01", predicateTermId="is_a",
            objectTerm="dingdan", content="订单D01 is_a dingdan",
            assertions=_assertion("订单D01 is_a dingdan")))
        key = store.resolveSubjectKey("default", "订单D01")
        reg.assignSubjectType(key, "dingdan")
        anchors = GraphFactWalker(store, agentId="default")._expandedAnchors(
            "Order", "default")
        assert key in anchors, "英文标签查询应锚出该概念实例"


@pytest.fixture()
def mcp_app(store, monkeypatch):
    token = "test-mcp-service-token"
    monkeypatch.setenv("NEUROVA_SERVICE_TOKEN", token)
    import neurova.mcp_ontology_server as mod

    monkeypatch.setattr(mod, "_store", lambda: store)
    _seedMultilingual(store)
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


class TestOntologyQueryMcpMultilingual:
    @pytest.mark.asyncio
    async def test_mcp_tool_accepts_lang_and_matches_english_label(self, mcp_app):
        async with mcp_app["lifespan"](mcp_app["asgi"]):
            async with _mcpSession(mcp_app["asgi"], mcp_app["token"]) as session:
                res = await session.call_tool(
                    "ontology_query", {"query": "Order", "lang": "en"})
                payload = json.loads(res.content[0].text)
                assert payload["count"] >= 1, payload
                hit = next(m for m in payload["matches"]
                           if m["term_id"] == "dingdan")
                assert hit.get("matched_lang") == "en"

    @pytest.mark.asyncio
    async def test_mcp_tool_default_lang_keeps_legacy_shape(self, mcp_app):
        async with mcp_app["lifespan"](mcp_app["asgi"]):
            async with _mcpSession(mcp_app["asgi"], mcp_app["token"]) as session:
                res = await session.call_tool("ontology_query", {"query": "订单"})
                payload = json.loads(res.content[0].text)
                assert payload["count"] >= 1
                assert any(m["term_id"] == "dingdan" for m in payload["matches"])


class TestTurtleMultilingualExport:
    def test_default_export_unchanged_without_multilingual_flag(self, store):
        _seedMultilingual(store)
        default_text = serializeAll(store)
        assert '"Order"@en' not in default_text, "默认导出不应为多语言新增行"
        assert serializeAll(store) == default_text
        # 自家解析器仍能无损读回默认输出
        triples = parseTurtle(default_text)
        assert any("dingdan" in s for s, _p, _o in triples)

    def test_emit_multilingual_opt_in_outputs_language_tags(self, store):
        _seedMultilingual(store)
        text = serializeAll(store, emitMultilingual=True)
        assert '"Order"@en' in text
        assert '"purchase order"@en' in text
        # 自家解析器读得回（语言标签保留在宾语原文里）
        triples = parseTurtle(text)
        assert any(o == '"Order"@en' for _s, _p, o in triples)
        assert any(o == '"purchase order"@en' for _s, _p, o in triples)
