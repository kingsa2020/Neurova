# -*- coding: utf-8 -*-
"""HS-18 Q1 队列加固红灯/守卫测试（真实 SQLite 存储 + 假时钟，不用 MagicMock 冒充队列）。

覆盖：
1. evolution_jobs 迁移 v4 新增列与索引；
2. per-kind 并发槽位上限（单源配置）；
3. 空闲进展超时 vs 绝对超时区分（reportProgress 续命；renewLease 不续进展）；
4. 最大重试/超时达上限 → poison 进 DLQ 并写审计（不静默丢）；
5. 作用域分区幂等 key（重复入队合并 merge / 拒绝 reject）；
6. stats/API/Prometheus 指标暴露队列深度、重试数、DLQ 数。
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.evolution import job_queue as jqMod
from neurova.evolution.job_queue import EvolutionJobQueue

pytestmark = pytest.mark.timeout(120)

SCOPE_A = ("agent-a", "tenant-1", "alice", "direct")
SCOPE_B = ("agent-b", "tenant-1", "bob", "direct")


def _row(queue: EvolutionJobQueue, jobId: str):
    return queue._conn.execute(
        "SELECT * FROM evolution_jobs WHERE id=?", (jobId,)
    ).fetchone()


def test_migrationV4AddsHardeningColumnsAndIndexes(tmp_path):
    """Q1 加固迁移 v4 新增幂等分区/进展/超时/DLQ 列与索引。"""
    queue = EvolutionJobQueue(db_path=tmp_path / "jobs.db")
    try:
        cols = {r[1] for r in queue._conn.execute("PRAGMA table_info(evolution_jobs)")}
        assert {
            "scoped_idempotency_key", "last_progress_at", "absolute_deadline_at",
            "idle_timeout_seconds", "absolute_timeout_seconds", "timeout_reason",
            "poison", "dlq_reason", "dlq_at",
        } <= cols
        ver = queue._conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver >= 4
        indexes = {r[1] for r in queue._conn.execute("PRAGMA index_list(evolution_jobs)")}
        assert "idx_ej_scoped_idem" in indexes
    finally:
        queue.close()


def test_perKindSlotLimitsConcurrency(tmp_path):
    """per-kind 并发槽位：达到上限的 kind 不再被 claim，完成后释放槽位。"""
    queue = EvolutionJobQueue(
        db_path=tmp_path / "slots.db",
        kind_slots={"memory_distill": 1},
    )
    try:
        j1 = queue.enqueue("memory_distill", {"i": 1})
        j2 = queue.enqueue("memory_distill", {"i": 2})
        j3 = queue.enqueue("memory_consolidate", {"i": 3})

        c1 = queue.claim("worker-1")
        c2 = queue.claim("worker-2")
        c3 = queue.claim("worker-3")
        assert c1 is not None and c1["kind"] == "memory_distill"
        assert c2 is not None and c2["kind"] == "memory_consolidate"
        assert c3 is None, "memory_distill 槽位已满且其他 kind 已领完，不应再领取"

        assert queue.complete(c1["id"], c1["lease_token"]) is True
        c4 = queue.claim("worker-4")
        assert c4 is not None and c4["id"] == j2["job_id"]
    finally:
        queue.close()


def test_idleProgressTimeoutAndAbsoluteTimeoutDistinguished(tmp_path, monkeypatch):
    """空闲进展超时与绝对超时区分：reportProgress 续命，renewLease 不掩盖无进展卡死。"""
    queue = EvolutionJobQueue(
        db_path=tmp_path / "idle.db",
        max_attempts=3,
        lease_seconds=1000,
        idle_timeout_seconds=60,
    )
    try:
        j = queue.enqueue("memory_distill", {"i": 1})
        monkeypatch.setattr(jqMod.time, "time", lambda: 100.0)
        claimed = queue.claim("worker-1")
        assert claimed is not None and claimed["id"] == j["job_id"]

        # 180 时刻：距领取 80s > idle 60s（但 < lease 1000）→ 空闲超时回收
        monkeypatch.setattr(jqMod.time, "time", lambda: 180.0)
        assert queue.recover_stale() == 1
        row = _row(queue, j["job_id"])
        assert row["status"] == "failed_retryable"
        assert row["timeout_reason"] == "timeout_idle"

        # 重新领取（180）→ 200 报告进展 → 230 未超空闲 → 261 超空闲
        monkeypatch.setattr(jqMod.time, "time", lambda: 180.0)
        c2 = queue.claim("worker-2")
        assert c2 is not None
        assert queue.reportProgress(c2["id"], c2["lease_token"], now=200.0) is True
        monkeypatch.setattr(jqMod.time, "time", lambda: 230.0)
        assert queue.recover_stale() == 0, "有进展未超空闲不应回收"
        monkeypatch.setattr(jqMod.time, "time", lambda: 261.0)
        assert queue.recover_stale() == 1
        assert _row(queue, j["job_id"])["timeout_reason"] == "timeout_idle"
    finally:
        queue.close()

    # 绝对超时：即使持续报告进展，超过绝对截止时刻仍回收
    absQueue = EvolutionJobQueue(
        db_path=tmp_path / "abs.db",
        max_attempts=3,
        lease_seconds=1000,
        idle_timeout_seconds=60,
        absolute_timeout_seconds=100,
    )
    try:
        j = absQueue.enqueue("memory_distill", {"i": 2})
        monkeypatch.setattr(jqMod.time, "time", lambda: 100.0)
        c1 = absQueue.claim("worker-1")
        assert c1 is not None
        monkeypatch.setattr(jqMod.time, "time", lambda: 203.0)
        assert absQueue.reportProgress(c1["id"], c1["lease_token"], now=203.0) is True
        rowBefore = _row(absQueue, j["job_id"])
        assert rowBefore["absolute_deadline_at"] == pytest.approx(200.0)

        monkeypatch.setattr(jqMod.time, "time", lambda: 205.0)
        assert absQueue.recover_stale() == 1
        rowAfter = _row(absQueue, j["job_id"])
        assert rowAfter["status"] == "failed_retryable"
        assert rowAfter["timeout_reason"] == "timeout_absolute"
    finally:
        absQueue.close()


def test_poisonCapRoutesToDlqWithAudit(tmp_path, monkeypatch):
    """最大重试达上限与超时达重试上限 → poison 进 DLQ 且写审计（不静默丢）。"""
    import neurova.security.audit_logger as auditMod

    audits = []

    class _FakeAudit:
        def log(self, entry):
            audits.append(entry)
            return True

    monkeypatch.setattr(auditMod, "get_audit_logger", lambda: _FakeAudit())

    queue = EvolutionJobQueue(db_path=tmp_path / "dlq.db", max_attempts=2, lease_seconds=10)
    try:
        j = queue.enqueue("memory_distill", {"k": "v"})
        c1 = queue.claim("w1")
        assert c1 is not None
        assert queue.fail(c1["id"], c1["lease_token"], "first boom") is True
        assert _row(queue, j["job_id"])["status"] == "failed_retryable"

        # 第二轮失败达到 max_attempts=2 → poison 进 DLQ
        c2 = queue.claim("w1")
        assert c2 is not None
        assert queue.fail(c2["id"], c2["lease_token"], "second boom") is True
        row = _row(queue, j["job_id"])
        assert row["status"] == "failed"
        assert int(row["poison"]) == 1
        assert row["dlq_reason"]
        assert row["dlq_at"] is not None
        assert queue.dlq_count() == 1
        dlq = queue.list_dlq()
        assert len(dlq) == 1 and dlq[0]["id"] == j["job_id"]

        # 审计被调用（不静默丢）
        assert audits, "poison 进 DLQ 未写审计"
        assert any(j["job_id"] in str(e.details) or j["job_id"] in str(e.action) for e in audits)

        # 租约超时且 attempts 已满 → 直接 poison 进 DLQ
        q2 = EvolutionJobQueue(db_path=tmp_path / "dlq2.db", max_attempts=1, lease_seconds=10)
        try:
            j2 = q2.enqueue("memory_distill", {"k": 2})
            c = q2.claim("w1")
            assert c is not None
            q2._conn.execute("UPDATE evolution_jobs SET locked_at=0 WHERE id=?", (j2["job_id"],))
            q2._conn.commit()
            assert q2.recover_stale() == 1
            row2 = _row(q2, j2["job_id"])
            assert row2["status"] == "failed"
            assert int(row2["poison"]) == 1
            assert "timeout" in str(row2["dlq_reason"])
        finally:
            q2.close()
    finally:
        queue.close()


def test_scopedIdempotencyDedupeMergeReject(tmp_path):
    """作用域分区幂等 key：同作用域合并/拒绝，跨作用域互不冲突。"""
    from neurova.evolution.job_queue import DuplicateJobError

    queue = EvolutionJobQueue(db_path=tmp_path / "idem.db")
    try:
        first = queue.enqueue("memory_distill", {"v": 1}, idempotency_key="same", scope=SCOPE_A)
        assert first["created"] is True
        merged = queue.enqueue("memory_distill", {"v": 2}, idempotency_key="same", scope=SCOPE_A)
        assert merged["created"] is False and merged["deduped"] is True
        assert merged["job_id"] == first["job_id"]

        otherScope = queue.enqueue("memory_distill", {"v": 3}, idempotency_key="same", scope=SCOPE_B)
        assert otherScope["created"] is True and otherScope["job_id"] != first["job_id"]

        otherKind = queue.enqueue("memory_consolidate", {"v": 4}, idempotency_key="same", scope=SCOPE_A)
        assert otherKind["created"] is True and otherKind["job_id"] != first["job_id"]

        with pytest.raises(DuplicateJobError):
            queue.enqueue(
                "memory_distill", {"v": 5}, idempotency_key="same",
                scope=SCOPE_A, on_duplicate="reject",
            )

        # 不传 scope 保持旧行为：同 key 重复合并
        u1 = queue.enqueue("j", {"x": 1}, idempotency_key="unscoped")
        u2 = queue.enqueue("j", {"x": 2}, idempotency_key="unscoped")
        assert u1["created"] is True and u2["deduped"] is True and u2["job_id"] == u1["job_id"]
    finally:
        queue.close()


def test_statsAndHttpAndMetricsExposeQueueDepthRetriesDlq(tmp_path, monkeypatch):
    """stats 计数 + HTTP /runtime/evolution-queue/* + Prometheus /metrics 可见。"""
    import neurova.evolution.job_queue as jobQueueModule
    import neurova.security.audit_logger as auditMod

    monkeypatch.setattr(auditMod, "get_audit_logger", lambda: SimpleNamespace(log=lambda entry: True))

    queue = EvolutionJobQueue(db_path=tmp_path / "stats.db", max_attempts=2, lease_seconds=10)
    try:
        q1 = queue.enqueue("memory_distill", {"i": 1})
        q2 = queue.enqueue("memory_distill", {"i": 2})
        c1 = queue.claim("w1")
        assert c1 is not None
        queue.fail(c1["id"], c1["lease_token"], "boom1")  # attempts=1 < 2 → failed_retryable
        c2 = queue.claim("w1")
        assert c2 is not None
        queue.fail(c2["id"], c2["lease_token"], "boom2")  # attempts=2>=2 → DLQ
        stats = queue.stats()
        assert stats["depth"] >= 1
        assert stats["dlq"] == 1
        assert stats["retries"] >= 1
        assert "memory_distill" in stats["by_kind"]
        assert stats["by_kind"]["memory_distill"]["dlq"] == 1

        # HTTP 读面
        monkeypatch.setattr(jobQueueModule, "get_evolution_job_queue", lambda *a, **k: queue)
        from neurova.api.endpoints import runtime as runtimeMod
        from neurova.api.auth import get_current_user

        app = FastAPI()
        app.include_router(runtimeMod.router, prefix="/api/v1/runtime")
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "admin", "role": "admin"}
        client = TestClient(app)
        stStats = client.get("/api/v1/runtime/evolution-queue/stats")
        stDlq = client.get("/api/v1/runtime/evolution-queue/dlq")
        assert stStats.status_code == 200, stStats.text
        bodyStats = stStats.json()
        assert bodyStats["depth"] >= 1 and bodyStats["dlq"] == 1
        assert stDlq.status_code == 200, stDlq.text
        dlqBody = stDlq.json()
        assert dlqBody["count"] == 1 and dlqBody["items"][0]["id"] == q1["job_id"]

        # Prometheus 指标暴露
        from neurova.core.metrics import generate_metrics_text, get_metrics

        metrics = get_metrics()
        metrics.observe_evolution_queue()
        text = generate_metrics_text()
        assert "neurova_evolution_queue_depth" in text
        assert "neurova_evolution_queue_retries" in text
        assert "neurova_evolution_queue_dlq" in text
    finally:
        queue.close()
