# -*- coding: utf-8 -*-
"""HS-13 合并复核队列持久化、作用域隔离、Q1 租约与旧内存队列退役守卫。

覆盖：
1. memory 域 v15 additive 迁移创建 merge_review_queue 表（四元作用域列 + 唯一索引）；
2. 入队后新连接/新 SleepConsolidation 实例（重启恢复）直接可读；
3. 跨作用域/跨用户/跨 chat_scope 不可见、同 merge_id 不同作用域互不覆盖；
4. 决议幂等（重复同决议返回同记录、不重复改时间；不同决议拒绝冲突；跨作用域决议返回 None）；
5. Q1 租约语义（claim/并发互斥/过期接管恢复/主动释放）；
6. R8 守卫：旧进程内存队列 _merge_review_queue 彻底退役且 sleep_logs.json 不再写入该键；
7. HTTP /api/v1/sleep/{agent_id}/merge-reviews 与 resolve 作用域隔离与重启后可读。
"""
from __future__ import annotations

import inspect
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.sleep import (
    MemoryRecord,
    SleepConsolidation,
)
from neurova.cognitive_layers.memory_layer.sleep import SleepConsolidation as _SC

SCOPE_ALICE = ("agent-a", "tenant-a", "alice", "direct")
SCOPE_BOB = ("agent-a", "tenant-a", "bob", "direct")
SCOPE_ROOM = ("agent-a", "tenant-a", "alice", "room:r1")

UNIT = [1.0, 0.0, 0.0, 0.0]
SHORT = "登录页验证码在弱网下加载超时"
LONG = "登录页验证码在弱网下加载超时，重试两次后恢复"


def _record(
    rid: str,
    content: str,
    temperature: float,
    *,
    agent_id: str = SCOPE_ALICE[0],
    user_id: str = "alice",
    chat_scope: str = "direct",
) -> MemoryRecord:
    return MemoryRecord(
        id=rid,
        content=content,
        embedding=list(UNIT),
        categories=["conversation"],
        temperature=temperature,
        importance=60.0,
        recall_count=1,
        agent_id=agent_id,
        neuser_id=SCOPE_ALICE[1],
        user_id=user_id,
        metadata={"chat_scope": chat_scope},
    )


def _authHeaders(user_id: str, neuser_id: str = "tenant-a", role: str = "user") -> dict:
    return {
        "Authorization": "Bearer " + create_access_token({
            "sub": user_id,
            "user_id": user_id,
            "neuser_id": neuser_id,
            "tenant_id": neuser_id,
            "username": user_id,
            "role": role,
        })
    }


def test_migrationV15CreatesMergeReviewQueueTable(tmp_path):
    """memory 域 additive 迁移必须创建 merge_review_queue 表与作用域索引。"""
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agent-a", enable_buffer=False)
    conn = sqlite3.connect(manager._persist_db_path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "merge_review_queue" in tables
        cols = {r[1] for r in conn.execute("PRAGMA table_info(merge_review_queue)")}
        assert {
            "review_id", "merge_id", "agent_id", "neuser_id", "user_id", "chat_scope",
            "status", "resolution", "payload", "idempotency_key", "temperature_var",
            "lease_owner", "lease_expires", "retry_count", "created_at",
            "decided_at", "decided_by",
        } <= cols
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version >= 15
    finally:
        conn.close()


def test_enqueuePersistsAcrossNewConnectionAndRestart(tmp_path):
    """高方差合并入队后直接落 DB，新连接/新 SleepConsolidation 实例重启后立即可读。"""
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agent-a", enable_buffer=False)
    engine1 = SleepConsolidation(memory_manager=manager, archive_threshold=30.0)
    merged, _ = engine1.consolidate([
        _record("a", SHORT, 0.0),
        _record("b", LONG, 40.0),
    ])
    product = next(m for m in merged if m.merged_from)

    # 新建独立实例（模拟进程重启）直接读同一份 DB
    engine2 = SleepConsolidation(memory_manager=manager, archive_threshold=30.0)
    rows = engine2.getMergeReviewQueue(scope=SCOPE_ALICE, status="pending")
    assert len(rows) == 1
    assert rows[0]["merge_id"] == product.id
    assert rows[0]["status"] == "pending"
    assert rows[0]["source_memories"] == ["a", "b"]
    assert rows[0]["merge_stats"]["temperatureVar"] == 400.0


def test_scopeIsolationPreventsCrossUserAndCrossRoomVisibility(tmp_path):
    """跨用户/跨 chat_scope/跨租户严格隔离，同 merge_id 不同作用域互不覆盖。"""
    from neurova.cognitive_layers.memory_layer.merge_review_queue import MergeReviewQueueStore

    dbPath = str(tmp_path / "queue.db")
    store = MergeReviewQueueStore(db_path=dbPath)

    eAlice = store.enqueue(
        {"review_id": "rev-a", "merge_id": "m-1", "merge_stats": {"temperatureVar": 500.0}},
        scope=SCOPE_ALICE,
    )
    eBob = store.enqueue(
        {"review_id": "rev-b", "merge_id": "m-1", "merge_stats": {"temperatureVar": 300.0}},
        scope=SCOPE_BOB,
    )
    eRoom = store.enqueue(
        {"review_id": "rev-r", "merge_id": "m-1", "merge_stats": {"temperatureVar": 700.0}},
        scope=SCOPE_ROOM,
    )

    assert eAlice["review_id"] == "rev-a"
    assert eBob["review_id"] == "rev-b"
    assert eRoom["review_id"] == "rev-r"

    assert [r["review_id"] for r in store.listEntries(scope=SCOPE_ALICE)] == ["rev-a"]
    assert [r["review_id"] for r in store.listEntries(scope=SCOPE_BOB)] == ["rev-b"]
    assert [r["review_id"] for r in store.listEntries(scope=SCOPE_ROOM)] == ["rev-r"]

    # 跨作用域无法 resolve
    assert store.resolve("rev-a", resolution="accepted", decidedBy="bob", scope=SCOPE_BOB) is None
    assert store.get("rev-a", scope=SCOPE_ALICE)["status"] == "pending"


def test_idempotentResolutionAndConflictRejection(tmp_path):
    """决议幂等：重复同决议返回原记录不改 decided_at；不同决议抛出 ValueError。"""
    from neurova.cognitive_layers.memory_layer.merge_review_queue import MergeReviewQueueStore

    store = MergeReviewQueueStore(db_path=str(tmp_path / "idem.db"))
    store.enqueue({"review_id": "rev-1", "merge_id": "m-1", "merge_stats": {"temperatureVar": 100.0}}, scope=SCOPE_ALICE)

    first = store.resolve("rev-1", resolution="accepted", decidedBy="alice", scope=SCOPE_ALICE)
    assert first is not None and first["status"] == "resolved"
    assert first["decided_by"] == "alice"
    assert first["decided_at"]

    # 同决议重复调用 → 幂等返回同一结果
    second = store.resolve("rev-1", resolution="accepted", decidedBy="alice", scope=SCOPE_ALICE)
    assert second == first

    # 已决议项以不同结论重复决议 → 显式冲突报错
    with pytest.raises(ValueError):
        store.resolve("rev-1", resolution="rejected", decidedBy="alice", scope=SCOPE_ALICE)


def test_q1LeaseSemanticsClaimExpiryRecoveryAndRelease(tmp_path):
    """Q1 租约语义：认领互斥、未过期不可抢占、过期后自动接管恢复、主动释放。"""
    from neurova.cognitive_layers.memory_layer.merge_review_queue import MergeReviewQueueStore

    store = MergeReviewQueueStore(db_path=str(tmp_path / "lease.db"))
    store.enqueue({"review_id": "rev-l1", "merge_id": "m-l1", "merge_stats": {"temperatureVar": 200.0}}, scope=SCOPE_ALICE)

    t0 = 1_760_000_000.0
    claimed = store.claim("rev-l1", scope=SCOPE_ALICE, leaseOwner="worker-1", leaseTtlSeconds=60.0, now=t0)
    assert claimed is not None
    assert claimed["lease_owner"] == "worker-1"
    assert claimed["retry_count"] == 1

    # 租约有效期内另一 worker 不可抢占
    assert store.claim("rev-l1", scope=SCOPE_ALICE, leaseOwner="worker-2", leaseTtlSeconds=60.0, now=t0 + 30.0) is None

    # 超过租期后重启/新 worker 可自动接管恢复（retry_count 递增）
    recovered = store.claim("rev-l1", scope=SCOPE_ALICE, leaseOwner="worker-2", leaseTtlSeconds=60.0, now=t0 + 65.0)
    assert recovered is not None
    assert recovered["lease_owner"] == "worker-2"
    assert recovered["retry_count"] == 2

    # 仅持有者可主动释放
    assert store.releaseLease("rev-l1", scope=SCOPE_ALICE, leaseOwner="worker-1") is False
    assert store.releaseLease("rev-l1", scope=SCOPE_ALICE, leaseOwner="worker-2") is True
    assert store.get("rev-l1", scope=SCOPE_ALICE)["lease_owner"] == ""


def test_legacyInMemoryQueueRetiredAndNotWrittenToJsonLogs(tmp_path):
    """R8 退役守卫：SleepConsolidation 不再持有旧内存队列 _merge_review_queue 且不写进 JSON 日志。"""
    logPath = tmp_path / "sleep_logs.json"
    engine = SleepConsolidation(
        memory_manager=None, logs_store_path=str(logPath), archive_threshold=30.0,
    )
    assert not hasattr(engine, "_merge_review_queue"), "旧进程内存队列 _merge_review_queue 必须退役"
    src = inspect.getsource(_SC._persist_logs_locked)
    assert '"merge_review_queue"' not in src, "旧 JSON 日志写路径必须退役"

    engine.consolidate([
        _record("a", SHORT, 0.0),
        _record("b", LONG, 40.0),
    ])
    engine.persist_logs()

    raw = json.loads(logPath.read_text(encoding="utf-8"))
    assert "merge_review_queue" not in raw

    # 重启新实例仍可通过 DB 读回复核项（且兼容一次性迁移旧 JSON 残留）
    reloaded = SleepConsolidation(
        memory_manager=None, logs_store_path=str(logPath), archive_threshold=30.0,
    )
    assert len(reloaded.getMergeReviewQueue(scope=SCOPE_ALICE)) == 1


def test_sleepMergeReviewEndpointsScopedAndPersisted(tmp_path, monkeypatch):
    """HTTP 合并复核端点按四元作用域过滤，alice/bob 互不可见且重启后仍可读。"""
    monkeypatch.setenv("NEUROVA_JWT_SECRET_KEY", "hs13_http_test_secret_key_0123456789")
    from neurova.api.endpoints import sleep as sleepApi

    manager = MemoryManager(db_path=str(tmp_path / "api-mem.db"), agent_id="default", enable_buffer=False)
    engine = SleepConsolidation(memory_manager=manager, archive_threshold=30.0)
    engine.consolidate([
        _record("a", SHORT, 0.0, agent_id="default", user_id="alice"),
        _record("b", LONG, 40.0, agent_id="default", user_id="alice"),
    ])
    # 模拟重启换新 SleepConsolidation 实例
    restarted = SleepConsolidation(memory_manager=manager, archive_threshold=30.0)
    aliceAgent = SimpleNamespace(
        sleep_consolidation=restarted,
        memory_manager=manager,
        config=SimpleNamespace(owner_user_id="alice"),
    )
    bobAgent = SimpleNamespace(
        sleep_consolidation=restarted,
        memory_manager=manager,
        config=SimpleNamespace(owner_user_id="bob"),
    )

    app = FastAPI()
    app.include_router(sleepApi.router, prefix="/api/v1/sleep")

    def _fakeGetAgent(*args, **kwargs):
        user = args[1] if len(args) > 1 else kwargs.get("user")
        return aliceAgent if str((user or {}).get("user_id") or "") == "alice" else bobAgent

    with patch.object(sleepApi, "_get_agent", side_effect=_fakeGetAgent):
        client = TestClient(app)
        aliceList = client.get("/api/v1/sleep/default/merge-reviews", headers=_authHeaders("alice"))
        bobList = client.get("/api/v1/sleep/default/merge-reviews", headers=_authHeaders("bob"))
        assert aliceList.status_code == 200 and len(aliceList.json()) == 1
        assert bobList.status_code == 200 and bobList.json() == []

        reviewId = aliceList.json()[0]["review_id"]
        # bob 无法跨作用域 resolve
        bobResolve = client.post(
            f"/api/v1/sleep/default/merge-reviews/{reviewId}/resolve",
            json={"resolution": "accepted"},
            headers=_authHeaders("bob"),
        )
        assert bobResolve.status_code == 404

        # alice 幂等 resolve 成功
        ok1 = client.post(
            f"/api/v1/sleep/default/merge-reviews/{reviewId}/resolve",
            json={"resolution": "accepted"},
            headers=_authHeaders("alice"),
        )
        ok2 = client.post(
            f"/api/v1/sleep/default/merge-reviews/{reviewId}/resolve",
            json={"resolution": "accepted"},
            headers=_authHeaders("alice"),
        )
        assert ok1.status_code == 200 and ok1.json()["status"] == "resolved"
        assert ok2.status_code == 200 and ok2.json()["decided_at"] == ok1.json()["decided_at"]
