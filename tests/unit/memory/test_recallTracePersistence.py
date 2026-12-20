# -*- coding: utf-8 -*-
"""HS-03 持久检索追踪与读面（升级计划 波 1 / AO-4④ + AO-10⑤）。

钉住的契约：
- ``RecallTraceStore``（独立迁移域 ``memory_recall_traces`` v1）：record/get/list；
  作用域四元组过滤（跨作用域读不到）；保留期（默认 7 天）惰性清理；跨重开可读；
- 引擎 ``recall_flat`` / ``recall`` 落 metadata-only trace：默认开
  （``NEUROVA_RECALL_TRACE_PERSIST`` 未设即 on，``0`` 关）；payload 含查询短哈希
  （不存 query 原文、不存记忆正文）、final_top id/分、trace 节点；``last_trace["trace_id"]``；
- 检索 API 响应带 ``trace_id``（引擎有 trace 时）；
- 读面 ``GET /api/v1/memory/recall-traces/{trace_id}`` 与列表：作用域由
  身份+agent_id+chat_scope 推出，跨用户 404/空；非法 chat_scope 422。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


class _ProbeChannel:
    metadata = None

    def __init__(self, rows):
        from neurova.cognitive_layers.memory_layer.channels.base import ChannelMetadata

        self.metadata = ChannelMetadata(name="text", display_name="text", description="text")
        self.rows = rows

    async def retrieve(self, **kwargs):
        return list(self.rows)


class _ProbeRegistry:
    def __init__(self, channels):
        self.channels = channels

    def get_active(self):
        return list(self.channels)


def _probeEngine(tmp_path):
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr
    from neurova.cognitive_layers.memory_layer.channels.base import ChannelResult
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agentA")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        mid = manager.remember("检索追踪测试记忆：方案甲", metadata={})
    channel = _ProbeChannel([
        ChannelResult(memory_id=mid, content="检索追踪测试记忆：方案甲", score=0.9, channel="text"),
    ])
    engine = nr.NeurovaRecallEngine(
        memory_manager=manager,
        use_plugins=True,
        registry=_ProbeRegistry([channel]),
        fusion_mode="rrf",
    )
    return engine, manager, mid


@pytest.fixture(autouse=True)
def _isolate_trace_store(monkeypatch, tmp_path):
    resetter = None
    try:
        from neurova.cognitive_layers.memory_layer.recall_trace_store import (
            resetRecallTraceStore,
        )
        resetter = resetRecallTraceStore
    except Exception:  # noqa: BLE001 - 红灯期模块可能尚未存在，让用例自身断言失败
        resetter = None
    monkeypatch.setenv("NEUROVA_RECALL_TRACE_DB", str(tmp_path / "traces.db"))
    monkeypatch.delenv("NEUROVA_RECALL_TRACE_PERSIST", raising=False)
    if resetter is not None:
        resetter()
    yield
    if resetter is not None:
        resetter()


# ────────────────────────────────────────────────────────────
# 存储
# ────────────────────────────────────────────────────────────


def test_storeRecordGetListScopedAndPurge(tmp_path):
    from neurova.cognitive_layers.memory_layer.recall_trace_store import RecallTraceStore

    store = RecallTraceStore(str(tmp_path / "traces.db"))
    aliceScope = ("agentA", "alice", "alice", "direct")
    tid = store.record(scope=aliceScope, payload={"k": "v"}, now=1000.0)
    got = store.get(tid, scope=aliceScope)
    assert got is not None
    assert got["trace_id"] == tid
    assert got["scope"] == list(aliceScope)
    assert got["payload"] == {"k": "v"}
    assert store.get(tid, scope=("agentA", "bob", "bob", "direct")) is None
    assert [r["trace_id"] for r in store.list(scope=aliceScope, limit=10)] == [tid]
    assert store.list(scope=("agentA", "bob", "bob", "direct")) == []

    # 保留期惰性清理：旧行（t=0）在 8 天后的新写入触发清理（默认 7 天）
    oldId = store.record(scope=aliceScope, payload={"old": True}, now=0.0)
    assert store.get(oldId, scope=aliceScope) is not None
    newId = store.record(scope=aliceScope, payload={"new": True}, now=8 * 86400.0)
    assert store.get(oldId, scope=aliceScope) is None
    assert store.get(newId, scope=aliceScope) is not None

    # 跨重开可读（持久落盘）
    reopened = RecallTraceStore(str(tmp_path / "traces.db"))
    assert reopened.get(newId, scope=aliceScope)["payload"] == {"new": True}


# ────────────────────────────────────────────────────────────
# 引擎落 trace
# ────────────────────────────────────────────────────────────


def test_engineRecallFlatPersistsMetadataOnlyTrace(tmp_path):
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr
    from neurova.cognitive_layers.memory_layer.recall_trace_store import getRecallTraceStore

    engine, manager, mid = _probeEngine(tmp_path)
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        rows = engine.recall_flat(
            query="方案", limit=5, channels=[nr.RecallChannel.TEXT],
        )
    assert [m.memory_id for m in rows] == [mid]
    tid = engine.last_trace.get("trace_id")
    assert tid, f"默认应落 trace 并写 trace_id: {engine.last_trace}"
    stored = getRecallTraceStore().get(
        tid, scope=("agentA", "alice", "alice", "direct"),
    )
    assert stored is not None
    payload = stored["payload"]
    assert len(payload["query_hash"]) == 16
    assert "query" not in payload and "query" not in (payload.get("trace") or {}), (
        "默认 trace 不存查询原文"
    )
    assert payload["final_top"][0]["memory_id"] == mid
    assert "检索追踪测试记忆" not in str(payload), "trace 不存记忆正文"


def test_engineSkipsTraceWhenEnvOff(tmp_path, monkeypatch):
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr
    from neurova.cognitive_layers.memory_layer.recall_trace_store import getRecallTraceStore

    engine, manager, _mid = _probeEngine(tmp_path)
    monkeypatch.setenv("NEUROVA_RECALL_TRACE_PERSIST", "0")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        engine.recall_flat(query="方案", limit=5, channels=[nr.RecallChannel.TEXT])
    assert "trace_id" not in engine.last_trace
    assert getRecallTraceStore().list(scope=("agentA", "alice", "alice", "direct")) == []


def test_engineRecallReturnsTraceIdInMetadata(tmp_path):
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr

    engine, manager, _mid = _probeEngine(tmp_path)
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        result = engine.recall(query="方案", limit=5, channels=[nr.RecallChannel.TEXT])
    tid = result.metadata.get("trace_id")
    assert tid and tid == engine.last_trace.get("trace_id")


# ────────────────────────────────────────────────────────────
# 读面 API
# ────────────────────────────────────────────────────────────


def test_recallTraceApiScopeGateAndSearchResponseTraceId(monkeypatch):
    from neurova.api import endpoints as endpoints_mod
    from neurova.api.endpoints.memory import recall_trace as rt_api
    from neurova.api.error_handlers import register_error_handlers
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr
    from neurova.cognitive_layers.memory_layer.recall_trace_store import getRecallTraceStore
    from tests.auth_headers import bearerHeaders, overrideIdentity

    aliceScope = ("agentA", "alice", "alice", "direct")
    tid = getRecallTraceStore().record(scope=aliceScope, payload={"final_top": [], "marker": "x"})

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(rt_api.router, prefix="/api/v1/memory")
    with TestClient(app) as client:
        ok = client.get(
            f"/api/v1/memory/recall-traces/{tid}",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("alice"),
        )
        assert ok.status_code == 200, ok.text
        data = ok.json().get("data") or {}
        assert data.get("trace_id") == tid
        assert data.get("payload", {}).get("marker") == "x"

        other = client.get(
            f"/api/v1/memory/recall-traces/{tid}",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("bob"),
        )
        assert other.status_code == 404, other.text

        listed = client.get(
            "/api/v1/memory/recall-traces",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("alice"),
        )
        assert listed.status_code == 200, listed.text
        assert [r["trace_id"] for r in (listed.json().get("data") or {}).get("traces", [])] == [tid]

        bobList = client.get(
            "/api/v1/memory/recall-traces",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("bob"),
        )
        assert bobList.status_code == 200
        assert (bobList.json().get("data") or {}).get("traces") == []

        bad = client.get(
            f"/api/v1/memory/recall-traces/{tid}",
            params={"agent_id": "agentA", "chat_scope": "bad-scope"},
            headers=bearerHeaders("alice"),
        )
        assert bad.status_code == 422, bad.text

    # 增强检索响应带 trace_id（引擎 last_trace 有则回填）
    from neurova.api.endpoints.enhanced_memory_search_api import router

    class _Engine:
        fusion_mode = "rrf"
        last_trace = {"trace_id": "tr_abc"}

        def recall_flat(self, query, limit=20, **kwargs):
            return [nr.RecalledMemory(memory_id="m1", content="x", score=0.5,
                                      channel=nr.RecallChannel.TEXT, metadata={})]

    agent = SimpleNamespace(
        memory_agent=SimpleNamespace(recall_engine=_Engine()),
        config=SimpleNamespace(owner_user_id="u1"),
    )
    monkeypatch.setattr(endpoints_mod, "_app_state", {
        "agents": {"agent-a": agent}, "default_agent_id": "agent-a",
    })
    app2 = FastAPI()
    app2.state.agents = {"agent-a": agent}
    app2.include_router(router, prefix="/v1/enhanced-memory-search")
    overrideIdentity(app2, {"user_id": "u1", "username": "u1", "role": "user", "neuser_id": "u1"})
    with TestClient(app2) as client2:
        got = client2.post("/v1/enhanced-memory-search/search", json={"query": "方案"})
        assert got.status_code == 200, got.text
        assert got.json()["data"].get("trace_id") == "tr_abc"
