# -*- coding: utf-8 -*-
"""HS-16 统一 LLM 调用账本红灯/守卫测试：DB 迁移/默认无原文/full opt-in 脱敏与保留清理/
作用域隔离/状态错误分类/fail-soft/真实记忆调用点接线/HTTP 读 API。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token

pytestmark = pytest.mark.timeout(120)

SCOPE_ALICE = ("agent-ledger", "tenant-1", "alice", "direct")
SCOPE_BOB = ("agent-ledger", "tenant-1", "bob", "direct")
SCOPE_ROOM = ("agent-ledger", "tenant-1", "alice", "room:r1")


def _authHeaders(user_id: str = "alice", neuser_id: str = "tenant-1") -> dict:
    return {
        "Authorization": "Bearer "
        + create_access_token({
            "sub": user_id,
            "user_id": user_id,
            "neuser_id": neuser_id,
            "tenant_id": neuser_id,
            "username": user_id,
            "role": "user",
        })
    }


def test_migrationV16CreatesLlmRequestLedgerTable(tmp_path):
    """memory 域 v16 additive 迁移必须创建 llm_request_ledger 表与作用域索引。"""
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agent-ledger", enable_buffer=False)
    conn = sqlite3.connect(manager._persist_db_path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "llm_request_ledger" in tables
        cols = {r[1] for r in conn.execute("PRAGMA table_info(llm_request_ledger)")}
        assert {
            "request_id", "agent_id", "neuser_id", "user_id", "chat_scope",
            "purpose", "model", "tokens_in", "tokens_out", "latency_ms",
            "status", "error_kind", "prompt_json", "reply_json", "created_at",
        } <= cols
        indexes = {r[1] for r in conn.execute("PRAGMA index_list(llm_request_ledger)")}
        assert any("scope" in name for name in indexes)
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver >= 16
    finally:
        conn.close()


def test_defaultMetadataOnlyAndFullOptInWithRedactionAndRetentionCleanup(tmp_path, monkeypatch):
    """默认只记 metadata 不存 prompt/reply；full opt-in 脱敏落库且 1 天后清理、7 天后整行删除。"""
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        LLM_LEDGER_FULL_ENV,
        LLM_LEDGER_FULL_RETENTION_DAYS,
        LLM_LEDGER_RETENTION_DAYS,
        LlmRequestLedgerStore,
        recordLlmRequest,
    )

    monkeypatch.delenv(LLM_LEDGER_FULL_ENV, raising=False)
    monkeypatch.delenv("NEUROVA_LLM_LEDGER", raising=False)
    dbPath = str(tmp_path / "ledger.db")
    store = LlmRequestLedgerStore(db_path=dbPath)
    t0 = 1_800_000_000.0
    secretKey = "sk-abcdef1234567890abcdef1234567890"
    secretPhone = "13800138000"

    # 1. 默认 metadata-only：即使传了 prompt/reply 也不落原文
    rowDefault = store.record(
        scope=SCOPE_ALICE,
        purpose="distill",
        model="gpt-test",
        tokens_in=120,
        tokens_out=45,
        latency_ms=88.5,
        status="ok",
        prompt=f"用户密钥 {secretKey}，手机号 {secretPhone}",
        reply="提取候选 1",
        now=t0,
    )
    assert rowDefault is not None
    assert rowDefault["purpose"] == "distill"
    assert rowDefault["model"] == "gpt-test"
    assert rowDefault["tokens_in"] == 120
    assert rowDefault["tokens_out"] == 45
    assert rowDefault["prompt"] == ""
    assert rowDefault["reply"] == ""
    assert secretKey not in json.dumps(rowDefault, ensure_ascii=False)

    # 2. full opt-in：落脱敏后的内容，绝不含原始密钥/手机号
    monkeypatch.setenv(LLM_LEDGER_FULL_ENV, "on")
    rowFull = recordLlmRequest(
        scope=SCOPE_ALICE,
        purpose="reflect",
        model="gpt-test",
        tokens_in=200,
        tokens_out=60,
        latency_ms=120.0,
        status="failed",
        error_kind="timeout",
        prompt=f"请分析 {secretKey} 与手机号 {secretPhone}",
        reply="失败回显",
        now=t0 + 100,
        db_path=dbPath,
    )
    assert rowFull is not None
    assert rowFull["status"] == "failed"
    assert rowFull["error_kind"] == "timeout"
    assert rowFull["prompt"], "full opt-in 时 prompt 应落库"
    assert secretKey not in rowFull["prompt"], "prompt 未脱敏泄露了原始密钥"
    assert secretPhone not in rowFull["prompt"], "prompt 未脱敏泄露了原始手机号"
    assert rowFull["reply"]

    # 3. full 内容超过 1 天后清理（metadata 行保留在 7 天保留期内）
    tAfter1d = t0 + 100 + (LLM_LEDGER_FULL_RETENTION_DAYS + 0.2) * 86400.0
    cleaned = store.pruneExpired(now=tAfter1d)
    assert cleaned >= 1
    rowsAfter1d = store.listEntries(scope=SCOPE_ALICE, limit=10)
    byId1 = {r["request_id"]: r for r in rowsAfter1d}
    assert rowFull["request_id"] in byId1, "full 内容清理不得误删 metadata 行"
    assert byId1[rowFull["request_id"]]["prompt"] == ""
    assert byId1[rowFull["request_id"]]["reply"] == ""

    # 4. 超过总体保留期（7 天）整行删除
    tAfter8d = t0 + (LLM_LEDGER_RETENTION_DAYS + 1.0) * 86400.0
    pruned = store.pruneExpired(now=tAfter8d)
    assert pruned >= 2
    assert store.listEntries(scope=SCOPE_ALICE, limit=10) == []


def test_switchOffScopeIsolationAndAggregationAndErrorClassification(tmp_path, monkeypatch):
    """开关 off 不落库；四元作用域严格隔离；聚合按 model/purpose/day 统计；错误分类单源。"""
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        LLM_LEDGER_ENV,
        LlmRequestLedgerStore,
        classifyLlmError,
        recordLlmRequest,
    )

    dbPath = str(tmp_path / "iso.db")
    store = LlmRequestLedgerStore(db_path=dbPath)
    t0 = 1_800_000_000.0

    store.record(scope=SCOPE_ALICE, purpose="distill", model="model-a", tokens_in=10, tokens_out=5, latency_ms=20.0, status="ok", now=t0)
    store.record(scope=SCOPE_ALICE, purpose="rerank", model="model-b", tokens_in=30, tokens_out=0, latency_ms=15.0, status="failed", error_kind="timeout", now=t0 + 10)
    store.record(scope=SCOPE_BOB, purpose="distill", model="model-a", tokens_in=99, tokens_out=99, latency_ms=50.0, status="ok", now=t0)
    store.record(scope=SCOPE_ROOM, purpose="standing_synthesis", model="model-c", tokens_in=7, tokens_out=3, latency_ms=9.0, status="ok", now=t0)

    aliceRows = store.listEntries(scope=SCOPE_ALICE, limit=20)
    bobRows = store.listEntries(scope=SCOPE_BOB, limit=20)
    roomRows = store.listEntries(scope=SCOPE_ROOM, limit=20)
    assert len(aliceRows) == 2
    assert len(bobRows) == 1 and bobRows[0]["tokens_in"] == 99
    assert len(roomRows) == 1 and roomRows[0]["purpose"] == "standing_synthesis"

    byModel = store.aggregate(scope=SCOPE_ALICE, group_by="model")
    byPurpose = store.aggregate(scope=SCOPE_ALICE, group_by="purpose")
    byDay = store.aggregate(scope=SCOPE_ALICE, group_by="day")
    assert {r["key"]: r for r in byModel}["model-a"]["calls"] == 1
    assert {r["key"]: r for r in byPurpose}["distill"]["tokens_in"] == 10
    assert sum(r["calls"] for r in byDay) == 2
    assert all(r["calls"] <= 2 for r in byModel)

    # 开关 off：不落库返回 None
    monkeypatch.setenv(LLM_LEDGER_ENV, "off")
    assert recordLlmRequest(scope=SCOPE_ALICE, purpose="distill", model="model-a", db_path=dbPath) is None
    assert len(store.listEntries(scope=SCOPE_ALICE, limit=20)) == 2
    monkeypatch.delenv(LLM_LEDGER_ENV, raising=False)

    # 错误分类单源
    assert classifyLlmError(TimeoutError("request timeout")) == "timeout"
    assert classifyLlmError(RuntimeError("429 rate limit exceeded")) == "rate_limit"
    assert classifyLlmError(RuntimeError("401 unauthorized")) == "auth"
    assert classifyLlmError(ConnectionError("network unreachable")) == "network"
    try:
        json.loads("{bad")
    except json.JSONDecodeError as exc:
        assert classifyLlmError(exc) == "parse"
    assert classifyLlmError(ValueError("weird failure")) == "unknown"


def test_recordLlmRequestFailSoftOnDbError(tmp_path, monkeypatch):
    """记账落库故障必须 fail-soft 返回 None，不得向调用方抛异常阻断主流程。"""
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import recordLlmRequest

    monkeypatch.delenv("NEUROVA_LLM_LEDGER", raising=False)
    # 目录路径当 SQLite 文件 → 打开必定失败
    badPath = str(tmp_path)
    result = recordLlmRequest(
        scope=SCOPE_ALICE, purpose="distill", model="model-a", db_path=badPath,
    )
    assert result is None


def test_memoryCallSitesRecordLedger(tmp_path, monkeypatch):
    """记忆相关 4 个真实调用点（睡眠归纳/常驻合成/模型重排/distiller）均触发账本记录且默认无原文。"""
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        LlmRequestLedgerStore,
        resetLlmRequestLedgerStore,
        setLlmRequestLedgerStoreForTest,
    )

    dbPath = str(tmp_path / "callsites.db")
    store = LlmRequestLedgerStore(db_path=dbPath)
    resetLlmRequestLedgerStore()
    setLlmRequestLedgerStoreForTest(store)
    try:
        # 1. 睡眠归纳 induceSchemaForCluster
        from neurova.cognitive_layers.memory_layer import sleep_induction as si

        capturedPayloads = []

        def fakeInductionLlm(prompt: str) -> str:
            capturedPayloads.append(prompt)
            return json.dumps({"entity": "发布流程", "relation": "requires", "value": "双签", "confidence": 0.9})

        si.induceSchemaForCluster(
            [{"id": "m1", "content": "发布前需要直属上级和财务双签"}],
            fakeInductionLlm,
            scope=SCOPE_ALICE,
        )

        # 2. 常驻答案合成 synthesizeStandingAnswer
        from neurova.cognitive_layers.memory_layer import standing_answers as sa

        def fakeSynthesizeLlm(prompt: str) -> str:
            return json.dumps({
                "answer": "报销审批需要直属上级和财务双签完成流程。",
                "used_ids": ["ev-1", "ev-2", "ev-3"],
            })

        evidence = [
            SimpleNamespace(id="ev-1", content="报销需要直属上级签字"),
            SimpleNamespace(id="ev-2", content="报销需要财务双签"),
            SimpleNamespace(id="ev-3", content="报销审批必须走双签流程"),
        ]
        sa.synthesizeStandingAnswer("报销审批流程", evidence, fakeSynthesizeLlm, scope=SCOPE_ALICE)

        # 3. 模型重排 llm_rerank_provider
        from neurova.knowledge.rerank.llm_rerank_provider import buildLlmRerankProvider

        provider = buildLlmRerankProvider(
            lambda prompt: json.dumps({"scores": [{"index": 0, "score": 0.9}, {"index": 1, "score": 0.2}]}),
            scope=SCOPE_ALICE,
        )
        provider("报销流程", ["报销需要双签", "食堂菜单"])

        # 4. distiller._distillWindow 真实异步 LLM 调用
        from neurova.memory import distiller as distMod

        async def fakeChat(messages, **kwargs):
            return {
                "success": True,
                "response": {
                    "content": json.dumps([{"content": "发布前需要直属上级和财务双签确认", "importance": 0.7, "category": "fact"}]),
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                },
            }

        fakeAgent = SimpleNamespace(
            agent_id="agent-ledger",
            config=SimpleNamespace(agent_id="agent-ledger", user_id="alice", neuser_id="tenant-1"),
            memory_manager=None,
            llm_client=SimpleNamespace(chat=fakeChat),
        )
        asyncio.run(
            distMod._distillWindow(
                fakeAgent,
                "我们今天开会确认发布前需要直属上级和财务双签才能上线",
                source_sentence="发布前需要直属上级和财务双签",
                scope=SCOPE_ALICE,
            )
        )

        rows = store.listEntries(scope=SCOPE_ALICE, limit=50)
        purposes = {r["purpose"] for r in rows}
        assert "sleep_induction" in purposes, f"睡眠归纳未入账本: {purposes}"
        assert "standing_synthesis" in purposes, f"常驻合成未入账本: {purposes}"
        assert "rerank" in purposes, f"模型重排未入账本: {purposes}"
        assert "distill" in purposes, f"distiller 未入账本: {purposes}"
        for r in rows:
            assert r["prompt"] == "" and r["reply"] == "", "默认模式不得落 prompt/reply 原文"
    finally:
        resetLlmRequestLedgerStore()


def test_httpLlmLedgerEndpointsScopedAndNoPromptLeak(tmp_path, monkeypatch):
    """HTTP 读面：聚合/明细按当前作用域过滤、默认无原文、跨用户不可见、坏参数 422。"""
    monkeypatch.setenv("NEUROVA_JWT_SECRET_KEY", "hs16_http_test_secret_0123456789")
    from neurova.api.endpoints.memory import llm_ledger as apiMod
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        LlmRequestLedgerStore,
        setLlmRequestLedgerStoreForTest,
    )

    store = LlmRequestLedgerStore(db_path=str(tmp_path / "http.db"))
    t0 = 1_800_000_000.0
    store.record(
        scope=("default", "tenant-1", "alice", "direct"),
        purpose="distill", model="gpt-a", tokens_in=42, tokens_out=18, latency_ms=30.0,
        status="ok", prompt="绝密提示词不能返回", now=t0,
    )
    store.record(
        scope=("default", "tenant-1", "bob", "direct"),
        purpose="distill", model="gpt-b", tokens_in=999, tokens_out=999, latency_ms=99.0,
        status="ok", now=t0,
    )
    setLlmRequestLedgerStoreForTest(store)
    try:
        app = FastAPI()
        app.include_router(apiMod.router, prefix="/api/v1/memory")
        client = TestClient(app)

        stAggResp = client.get(
            "/api/v1/memory/llm-ledger?agent_id=default&group_by=purpose&days=30",
            headers=_authHeaders("alice", "tenant-1"),
        )
        stAgg = stAggResp.status_code
        agg = stAggResp.json()
        assert stAgg == 200, agg
        aggRows = (agg.get("data") or {}).get("groups") or []
        assert any(r["key"] == "distill" and r["calls"] == 1 and r["tokens_in"] == 42 for r in aggRows)

        stEntResp = client.get(
            "/api/v1/memory/llm-ledger/entries?agent_id=default&purpose=distill",
            headers=_authHeaders("alice", "tenant-1"),
        )
        stEnt = stEntResp.status_code
        ent = stEntResp.json()
        assert stEnt == 200, ent
        entries = (ent.get("data") or {}).get("entries") or []
        assert len(entries) == 1
        assert "绝密提示词不能返回" not in json.dumps(ent, ensure_ascii=False)
        assert entries[0]["prompt"] == ""

        # Bob 只能看见自己的（tokens_in=999），看不见 Alice
        stBobResp = client.get(
            "/api/v1/memory/llm-ledger/entries?agent_id=default",
            headers=_authHeaders("bob", "tenant-1"),
        )
        stBob = stBobResp.status_code
        entBob = stBobResp.json()
        assert stBob == 200
        bobEntries = (entBob.get("data") or {}).get("entries") or []
        assert len(bobEntries) == 1 and bobEntries[0]["tokens_in"] == 999

        stBadScope = client.get(
            "/api/v1/memory/llm-ledger?agent_id=default&chat_scope=bad_scope",
            headers=_authHeaders("alice", "tenant-1"),
        ).status_code
        stBadGroup = client.get(
            "/api/v1/memory/llm-ledger?agent_id=default&group_by=bad_group",
            headers=_authHeaders("alice", "tenant-1"),
        ).status_code
        assert stBadScope == 422
        assert stBadGroup == 422
    finally:
        setLlmRequestLedgerStoreForTest(None)
