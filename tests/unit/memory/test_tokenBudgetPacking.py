# -*- coding: utf-8 -*-
"""HS-02 检索预算打包与源块展开（升级计划 reference_ag 超越 波 1）。

钉住的契约：
- ``packMemoriesByTokenBudget``：按顺序装包，top1 必回（超预算也保留），后续
  装不下跳过继续、恰好等于预算可装；非法预算（<=0 / 非整数）显式拒绝；
- ``expandRecallContext``：按当前请求作用域（manager.get_memory 的归属门）从
  记忆 metadata 的 ``context_before``/``context_after`` 展开邻接上下文，封顶
  单源常量 ``MEMORY_CONTEXT_CHAR_CAP``；跨作用域扩展不到、无字段时不加键；
- 检索 API（``/v1/enhanced-memory-search/search``）可选 ``token_budget`` /
  ``include_context``；缺省时不向引擎传额外参数、响应逐字段不变；
- 文档蒸馏把 chunk 的邻接上下文随候选 metadata 落库（confirm 后随 metadata
  进主库，召回读面可展开）。
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest


def _recall():
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr
    return nr


def _mem(mid: str, content: str, score: float = 1.0, **extra):
    nr = _recall()
    return nr.RecalledMemory(
        memory_id=mid, content=content, score=score,
        channel=nr.RecallChannel.TEXT, metadata={}, **extra,
    )


# ────────────────────────────────────────────────────────────
# 预算打包
# ────────────────────────────────────────────────────────────


def test_packAlwaysKeepsTop1EvenOverBudget():
    nr = _recall()
    memories = [_mem("a", "x" * 100), _mem("b", "y" * 5)]
    out = nr.packMemoriesByTokenBudget(memories, budgetTokens=10, tokenCounter=len)
    assert [m.memory_id for m in out["packed"]] == ["a"]
    assert [m.memory_id for m in out["skipped"]] == ["b"]
    assert out["usedTokens"] == 100
    assert out["budgetTokens"] == 10


def test_packSkipsOversizedAndKeepsPackingSmallerLater():
    nr = _recall()
    memories = [
        _mem("a", "x" * 100),
        _mem("b", "y" * 15),
        _mem("c", "z" * 20),
        _mem("d", "w" * 3),
    ]
    out = nr.packMemoriesByTokenBudget(memories, budgetTokens=120, tokenCounter=len)
    assert [m.memory_id for m in out["packed"]] == ["a", "b", "d"]
    assert [m.memory_id for m in out["skipped"]] == ["c"]
    assert out["usedTokens"] == 118


def test_packExactBoundaryFitsAndInvalidBudgetRejected():
    nr = _recall()
    memories = [_mem("a", "x" * 6), _mem("b", "y" * 4), _mem("c", "z" * 1)]
    out = nr.packMemoriesByTokenBudget(memories, budgetTokens=10, tokenCounter=len)
    assert [m.memory_id for m in out["packed"]] == ["a", "b"]
    assert [m.memory_id for m in out["skipped"]] == ["c"]

    for bad in (0, -5, 1.5, "10", True, None):
        with pytest.raises(ValueError):
            nr.packMemoriesByTokenBudget(memories, budgetTokens=bad, tokenCounter=len)


def test_packCountsExpandedContextTokens():
    mem = _mem(
        "a", "正文",
        context_before="前" * 5, context_after="后" * 5,
    )
    nr = _recall()
    out = nr.packMemoriesByTokenBudget([mem], budgetTokens=5, tokenCounter=len)
    # 正文+前文+后文计入（用于预算核算）；top1 仍必回
    assert out["usedTokens"] == len("正文\n" + "前" * 5 + "\n" + "后" * 5)
    assert out["packed"] == [mem]


# ────────────────────────────────────────────────────────────
# includeContext 展开（作用域 + 封顶）
# ────────────────────────────────────────────────────────────


def test_includeContextExpandsOnlyOwnScopeAndCaps(tmp_path):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    nr = _recall()
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agentA")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        mid = manager.remember(
            "正文内容",
            metadata={"context_before": "前" * 400, "context_after": "后" * 10},
        )
        plain_id = manager.remember("无上下文记忆")

    rm = _mem(mid, "正文内容")
    plain = _mem(plain_id, "无上下文记忆")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        nr.expandRecallContext([rm, plain], manager)
    assert rm.context_before == "前" * nr.MEMORY_CONTEXT_CHAR_CAP
    assert rm.context_after == "后" * 10
    d = rm.to_dict()
    assert d["context_before"] == "前" * nr.MEMORY_CONTEXT_CHAR_CAP
    assert d["context_after"] == "后" * 10
    # 无上下文字段不凭空加键（缺省输出逐字段不变）
    plain_dict = plain.to_dict()
    assert "context_before" not in plain_dict and "context_after" not in plain_dict

    # 跨作用域：同 id 在别的作用域展开不到（get_memory 归属门拒绝）
    foreign = _mem(mid, "正文内容")
    with manager.request_scope(neuser_id="bob", user_id="bob"):
        nr.expandRecallContext([foreign], manager)
    assert foreign.context_before == "" and foreign.context_after == ""
    assert "context_before" not in foreign.to_dict()


# ────────────────────────────────────────────────────────────
# 检索 API 透传与缺省不变
# ────────────────────────────────────────────────────────────


def test_searchApiPassesBudgetAndContextOnlyWhenRequested(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api import endpoints as endpoints_mod
    from neurova.api.endpoints.enhanced_memory_search_api import router
    from tests.auth_headers import overrideIdentity

    nr = _recall()
    calls = []

    class Engine:
        fusion_mode = "rrf"
        last_trace = {"budget": {"budgetTokens": 50, "usedTokens": 3, "packed": ["a"], "skipped": ["b"]}}

        def recall_flat(self, query, limit=20, **kwargs):
            calls.append({"query": query, "limit": limit, "kwargs": dict(kwargs)})
            return [
                nr.RecalledMemory(memory_id="a", content="甲" * 100, score=0.9,
                                  channel=nr.RecallChannel.TEXT, metadata={}),
            ]

    engine = Engine()
    agent = SimpleNamespace(
        memory_agent=SimpleNamespace(recall_engine=engine),
        config=SimpleNamespace(owner_user_id="u1"),
    )
    monkeypatch.setattr(endpoints_mod, "_app_state", {
        "agents": {"agent-a": agent}, "default_agent_id": "agent-a",
    })
    app = FastAPI()
    app.state.agents = {"agent-a": agent}
    app.include_router(router, prefix="/v1/enhanced-memory-search")
    overrideIdentity(app, {"user_id": "u1", "username": "u1", "role": "user", "neuser_id": "u1"})

    with TestClient(app) as client:
        # 缺省：不向引擎传额外参数，响应无 budget 键（逐字段不变）
        base = client.post("/v1/enhanced-memory-search/search", json={"query": "记忆"})
        assert base.status_code == 200, base.text
        assert calls[-1]["kwargs"] == {}
        assert "budget" not in base.json()["data"]

        # 显式请求：透传 tokenBudget/includeContext，并带 budget 摘要
        got = client.post(
            "/v1/enhanced-memory-search/search",
            json={"query": "记忆", "token_budget": 50, "include_context": True},
        )
        assert got.status_code == 200, got.text
        assert calls[-1]["kwargs"] == {"tokenBudget": 50, "includeContext": True}
        data = got.json()["data"]
        assert data["budget"]["budgetTokens"] == 50
        assert data["include_context"] is True

        # 非法 token_budget（0/负）在请求边界 4xx 拒绝
        bad = client.post(
            "/v1/enhanced-memory-search/search",
            json={"query": "记忆", "token_budget": 0},
        )
        assert 400 <= bad.status_code < 500, bad.text


# ────────────────────────────────────────────────────────────
# 文档蒸馏：邻接上下文随候选 metadata 落库
# ────────────────────────────────────────────────────────────


def test_documentDistillationPersistsChunkNeighborContext(tmp_path, monkeypatch):
    from neurova.knowledge.document_pipeline import ParsedDocument, addChunkContext
    from neurova.memory import distiller
    from neurova.memory.pending_memory import PendingMemoryStore

    scope_a = ("agent-a", "tenant-a", "user-a", "direct")
    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
    distiller.resetDistillerBreaker("agent-a")
    counter = {"n": 0}

    class Llm:
        async def chat(self, messages, temperature=0.0, max_tokens=None):
            counter["n"] += 1
            return SimpleNamespace(content=json.dumps([
                {"content": f"项目使用蓝色发布版本{counter['n']}",
                 "category": "project", "memory_type": "semantic"},
            ], ensure_ascii=False))

    parsed = ParsedDocument(
        doc_id="doc-a", source_type="md", source_path="a.md", ingest_time="",
        content="", metadata={}, chunks=[
            {"chunk_id": "a1", "doc_id": "doc-a", "content": "发布流程必须经过预发布环境并完成检查。"},
            {"chunk_id": "a2", "doc_id": "doc-a", "content": "蓝色环境承载本次发布的最终验证。"},
        ],
    )
    addChunkContext(parsed, contextChars=120)
    agent = SimpleNamespace(config=SimpleNamespace(agent_id="agent-a"), llm_client=Llm())
    try:
        result = asyncio.run(distiller.distillDocumentMemory(
            agent, parsed, scope=scope_a, source_id="doc-a",
        ))
        assert result["submitted"] >= 2, result
        metas = [r.get("metadata") or {} for r in store.list_pending(scope=scope_a)]
        assert any(str(m.get("context_after") or "").startswith("蓝色环境") for m in metas), metas
        assert any(str(m.get("context_before") or "").startswith("发布流程") for m in metas), metas
    finally:
        store.close()
