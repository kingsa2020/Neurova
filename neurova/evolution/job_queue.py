# -*- coding: utf-8 -*-
"""技能进化异步作业队列

动机：Neurova 的进化提案此前在 post_chat 同步
直跑——分析失败即丢、无重试、崩溃留半态。本队列把"提案产生"与"提案消费"
解耦为持久作业：

- SQLite 单表 + WAL/busy_timeout（对齐 skill_engine/store.py 纪律）；
- idempotency_key UNIQUE 去重（同回合重复 enqueue 不双行）；
- claim 用 BEGIN IMMEDIATE 原子领取 + 租约（locked_at/lease），并发 worker
  不会互抢同一作业；
- 租约过期 = 崩溃恢复：recover_stale 把 running 超时作业重置 pending；
- 失败可重试：attempts < max_attempts → failed_retryable，否则 failed。

开关默认**接管** post_chat 进化步（SettingPage 高级选项卡可关；
NEUROVA_EVOLUTION_QUEUE 显式值最优先，见 queue_enabled 三级优先级）。
2026-09-15 收口前曾默认关，用户拍板翻转。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.core.db_migration import migrate as apply_migrations, register_migration
from neurova.core.data_root import get_data_root
from neurova.core.lazy_singleton import lazySingleton

logger = get_logger(__name__)

# schema 版本域：作业表建表/索引经注册表演进（审计 3.4-10）
EVOLUTION_JOBS_DOMAIN = "evolution_jobs"

register_migration(
    1,
    """
    CREATE TABLE IF NOT EXISTS evolution_jobs (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        payload_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','running','done','failed_retryable','failed')),
        attempts INTEGER NOT NULL DEFAULT 0,
        locked_by TEXT,
        locked_at REAL,
        result_json TEXT,
        error TEXT,
        idempotency_key TEXT UNIQUE,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_ej_claim
        ON evolution_jobs(status, created_at);
    """,
    domain=EVOLUTION_JOBS_DOMAIN,
)
register_migration(
    2,
    "ALTER TABLE evolution_jobs ADD COLUMN lease_token TEXT",
    domain=EVOLUTION_JOBS_DOMAIN,
)


def _migrate_scoped_backoff(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(evolution_jobs)")}
    for name, definition in (
        ("agent_id", "TEXT NOT NULL DEFAULT ''"),
        ("neuser_id", "TEXT NOT NULL DEFAULT ''"),
        ("user_id", "TEXT NOT NULL DEFAULT ''"),
        ("chat_scope", "TEXT NOT NULL DEFAULT ''"),
        ("next_run_at", "REAL NOT NULL DEFAULT 0"),
        ("checkpoint_json", "TEXT NOT NULL DEFAULT '{}'"),
    ):
        if name not in existing:
            conn.execute(f"ALTER TABLE evolution_jobs ADD COLUMN {name} {definition}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ej_scope_claim ON evolution_jobs"
        " (agent_id, neuser_id, user_id, chat_scope, status, next_run_at)"
    )


register_migration(3, _migrate_scoped_backoff, domain=EVOLUTION_JOBS_DOMAIN)


def _migrate_hardening(conn: sqlite3.Connection) -> None:
    """Q1 加固 v4：作用域幂等 key、进展/超时列、DLQ/poison 列与索引。"""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(evolution_jobs)")}
    for name, definition in (
        ("scoped_idempotency_key", "TEXT"),
        ("last_progress_at", "REAL NOT NULL DEFAULT 0"),
        ("absolute_deadline_at", "REAL"),
        ("idle_timeout_seconds", "REAL"),
        ("absolute_timeout_seconds", "REAL"),
        ("timeout_reason", "TEXT NOT NULL DEFAULT ''"),
        ("poison", "INTEGER NOT NULL DEFAULT 0"),
        ("dlq_reason", "TEXT NOT NULL DEFAULT ''"),
        ("dlq_at", "REAL"),
    ):
        if name not in existing:
            conn.execute(f"ALTER TABLE evolution_jobs ADD COLUMN {name} {definition}")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_ej_scoped_idem"
        " ON evolution_jobs(scoped_idempotency_key)"
        " WHERE scoped_idempotency_key IS NOT NULL AND scoped_idempotency_key <> ''"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ej_kind_status ON evolution_jobs(kind, status)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ej_dlq ON evolution_jobs(poison, dlq_at)"
    )


register_migration(4, _migrate_hardening, domain=EVOLUTION_JOBS_DOMAIN)

_STATUS = ("pending", "running", "done", "failed_retryable", "failed")
_OPEN_STATUSES = ("pending", "running", "failed_retryable")
_DEFAULT_DB = get_data_root() / "evolution" / "jobs.db"

#: HS-18 单源默认：per-kind 并发槽位（空 = 不限，保持既有行为）、空闲/绝对超时（None = 不启用）
DEFAULT_KIND_SLOTS: Dict[str, int] = {}
DEFAULT_IDLE_TIMEOUT_SECONDS: Optional[float] = None
DEFAULT_ABSOLUTE_TIMEOUT_SECONDS: Optional[float] = None
KIND_SLOTS_ENV = "NEUROVA_EVOLUTION_KIND_SLOTS"


class DuplicateJobError(ValueError):
    """幂等 key 命中且 on_duplicate='reject' 时抛出的显式重复入队错误。"""


def queue_enabled() -> bool:
    """进化队列开关，三级优先（2026-09-15 收口 SettingPage 高级选项卡）：

    1. env NEUROVA_EVOLUTION_QUEUE 显式值（运维/测试逃生门，最优先）；
    2. app_settings advanced.evolution_queue_enabled（SettingPage 面，默认开）；
    3. 存储故障回退 True——提案走队列与走 inline 等价可达，不因设置
       IO 异常丢进化。
    """
    raw = str(os.environ.get("NEUROVA_EVOLUTION_QUEUE", "")).strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    try:
        from neurova.core.app_settings import get_advanced_settings

        return bool(get_advanced_settings().get("evolution_queue_enabled", True))
    except Exception:  # noqa: BLE001 - 设置存储故障默认开
        return True


class EvolutionJobQueue:
    """持久进化作业队列（线程安全，单例经 get_evolution_job_queue）。"""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        max_attempts: int = 3,
        lease_seconds: int = 300,
        *,
        kind_slots: Optional[Dict[str, int]] = None,
        idle_timeout_seconds: Optional[float] = None,
        absolute_timeout_seconds: Optional[float] = None,
    ):
        self.db_path = Path(
            db_path or os.environ.get("NEUROVA_EVOLUTION_JOBS_DB", str(_DEFAULT_DB))
        )
        self.max_attempts = max(1, int(max_attempts))
        self.lease_seconds = max(1, int(lease_seconds))
        slots = kind_slots
        if slots is None:
            rawSlots = str(os.environ.get(KIND_SLOTS_ENV, "") or "").strip()
            if rawSlots:
                try:
                    parsed = json.loads(rawSlots)
                    slots = parsed if isinstance(parsed, dict) else {}
                except (ValueError, TypeError):
                    slots = {}
            else:
                slots = DEFAULT_KIND_SLOTS
        self.kind_slots: Dict[str, int] = {
            str(k): int(v) for k, v in (slots or {}).items() if int(v) > 0
        }
        self.idle_timeout_seconds = (
            float(idle_timeout_seconds)
            if idle_timeout_seconds is not None
            else DEFAULT_IDLE_TIMEOUT_SECONDS
        )
        self.absolute_timeout_seconds = (
            float(absolute_timeout_seconds)
            if absolute_timeout_seconds is not None
            else DEFAULT_ABSOLUTE_TIMEOUT_SECONDS
        )
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            # 建表/索引经版本化迁移链（审计 3.4-10）：新库落 v1，旧库按
            # user_version 跳过；不再手拼 executescript
            apply_migrations(self._conn, EVOLUTION_JOBS_DOMAIN)
            self._conn.commit()

    # ── 生产端 ──────────────────────────────────────────

    def enqueue(
        self,
        kind: str,
        payload: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        *,
        scope: Optional[tuple] = None,
        idle_timeout_seconds: Optional[float] = None,
        absolute_timeout_seconds: Optional[float] = None,
        on_duplicate: str = "merge",
    ) -> Dict[str, Any]:
        """入队（同作用域同 kind 同 idempotency_key 去重；on_duplicate=merge|reject）。

        Returns: {"job_id", "created": bool, "deduped": bool}
        """
        mode = str(on_duplicate or "merge").strip().lower()
        if mode not in ("merge", "reject"):
            raise ValueError(f"非法 on_duplicate: {on_duplicate}（有效值: merge / reject）")
        if scope is not None:
            values = tuple(str(value or "") for value in scope)
            if len(values) != 4 or not all(values):
                raise ValueError("作业作用域必须为 agent/neuser/user/chat_scope 四元组")
        else:
            values = ("", "", "", "")
        now = time.time()
        job_id = f"ej_{uuid.uuid4().hex[:12]}"
        rawKey = idempotency_key or f"{kind}:{now}:{uuid.uuid4().hex[:6]}"
        # HS-18：带作用域时按 (kind, 四元作用域, 原始 key) 分区（v1 的 idempotency_key
        # UNIQUE 列写组合键，既保持旧索引约束又实现跨作用域互不冲突）
        scopedKey = "\0".join((str(kind), *values, str(rawKey))) if any(values) else str(rawKey)
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO evolution_jobs (id, kind, payload_json, idempotency_key,"
                    " scoped_idempotency_key, status, attempts, created_at, updated_at,"
                    " agent_id, neuser_id, user_id, chat_scope,"
                    " idle_timeout_seconds, absolute_timeout_seconds)"
                    " VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        job_id, kind, json.dumps(payload or {}, ensure_ascii=False, default=str),
                        scopedKey, scopedKey, now, now, *values,
                        idle_timeout_seconds, absolute_timeout_seconds,
                    ),
                )
                self._conn.commit()
                return {"job_id": job_id, "created": True, "deduped": False}
            except sqlite3.IntegrityError:
                row = self._conn.execute(
                    "SELECT id FROM evolution_jobs WHERE scoped_idempotency_key=? OR idempotency_key=?",
                    (scopedKey, scopedKey),
                ).fetchone()
                self._conn.commit()
                if mode == "reject":
                    raise DuplicateJobError(
                        f"重复入队被拒绝: kind={kind} key={scopedKey}"
                    )
                return {
                    "job_id": row["id"] if row else "",
                    "created": False,
                    "deduped": True,
                }

    # ── 消费端 ──────────────────────────────────────────

    def claim(
        self, worker_id: str, exclude_ids: tuple = (), *,
        scope: Optional[tuple] = None, kind: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """原子领取一个可执行作业（pending/failed_retryable 且租约空或已过期）。

        exclude_ids：本轮 drain 已试过的作业——单轮内不得自旋重试同一条
        （失败作业回可重试池等**下一轮**，重试节奏由 max_attempts/租约管）。
        """
        if scope is not None:
            scopeValues = tuple(str(value or "") for value in scope)
            if len(scopeValues) != 4 or not all(scopeValues):
                raise ValueError("领取作业必须提供完整作用域")
        else:
            scopeValues = ("", "", "", "")
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            clauses = ["status IN ('pending','failed_retryable')", "next_run_at <= ?"]
            params: List[Any] = [now]
            if scope is not None:
                clauses.append(
                    "agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?"
                )
                params.extend(scopeValues)
            else:
                clauses.append(
                    "agent_id='' AND neuser_id='' AND user_id='' AND chat_scope=''"
                )
            if kind:
                clauses.append("kind=?")
                params.append(str(kind))
            if exclude_ids:
                marks = ",".join("?" * len(exclude_ids))
                clauses.append(f"id NOT IN ({marks})")
                params.extend(exclude_ids)
            # HS-18：per-kind 并发槽位（同作用域下 running 数达上限的 kind 不可再领）
            if self.kind_slots:
                slotClauses = ["status='running'"]
                slotParams: List[Any] = []
                if scope is not None:
                    slotClauses.append(
                        "agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?"
                    )
                    slotParams.extend(scopeValues)
                else:
                    slotClauses.append(
                        "agent_id='' AND neuser_id='' AND user_id='' AND chat_scope=''"
                    )
                runningRows = self._conn.execute(
                    "SELECT kind, COUNT(*) AS c FROM evolution_jobs WHERE "
                    + " AND ".join(slotClauses)
                    + " GROUP BY kind",
                    slotParams,
                ).fetchall()
                runningByKind = {str(r["kind"]): int(r["c"]) for r in runningRows}
                fullKinds = [
                    k for k, limit in self.kind_slots.items()
                    if runningByKind.get(k, 0) >= int(limit)
                ]
                if fullKinds:
                    marks = ",".join("?" * len(fullKinds))
                    clauses.append(f"kind NOT IN ({marks})")
                    params.extend(fullKinds)
            row = self._conn.execute(
                "SELECT * FROM evolution_jobs WHERE " + " AND ".join(clauses)
                + " ORDER BY created_at ASC LIMIT 1",
                params,
            ).fetchone()
            if row is None:
                self._conn.rollback()
                return None
            leaseToken = uuid.uuid4().hex
            absLimit = (
                row["absolute_timeout_seconds"]
                if row["absolute_timeout_seconds"] is not None
                else self.absolute_timeout_seconds
            )
            absDeadline = row["absolute_deadline_at"]
            if absDeadline is None and absLimit is not None and float(absLimit) > 0:
                absDeadline = now + float(absLimit)
            idleLimit = (
                row["idle_timeout_seconds"]
                if row["idle_timeout_seconds"] is not None
                else self.idle_timeout_seconds
            )
            self._conn.execute(
                "UPDATE evolution_jobs SET status='running', attempts=attempts+1,"
                " locked_by=?, locked_at=?, lease_token=?, updated_at=?,"
                " last_progress_at=?, absolute_deadline_at=?,"
                " idle_timeout_seconds=COALESCE(idle_timeout_seconds, ?), timeout_reason=''"
                " WHERE id=?",
                (worker_id, now, leaseToken, now, now, absDeadline, idleLimit, row["id"]),
            )
            self._conn.commit()
            out = dict(row)
            out["attempts"] = int(row["attempts"]) + 1
            out["lease_token"] = leaseToken
            out["last_progress_at"] = now
            out["absolute_deadline_at"] = absDeadline
            out["idle_timeout_seconds"] = (
                row["idle_timeout_seconds"] if row["idle_timeout_seconds"] is not None else idleLimit
            )
            out["payload"] = self._load_payload(row["payload_json"])
            checkpoint = self._load_payload(row["checkpoint_json"])
            if checkpoint:
                out["payload"].setdefault("checkpoint", {}).update(checkpoint)
            out["scope"] = (
                row["agent_id"], row["neuser_id"], row["user_id"], row["chat_scope"],
            )
            return out

    def renewLease(self, jobId: str, leaseToken: str, *, now: Optional[float] = None) -> bool:
        """续租当前领取（只保租约不记进展；token 失效/换主返回 False）。"""
        nowTs = float(now if now is not None else time.time())
        with self._lock:
            cur = self._conn.execute(
                "UPDATE evolution_jobs SET locked_at=?, updated_at=?"
                " WHERE id=? AND status='running' AND lease_token=?",
                (nowTs, nowTs, jobId, leaseToken),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def reportProgress(
        self, jobId: str, leaseToken: str, *, now: Optional[float] = None,
    ) -> bool:
        """HS-18：上报真实进展（刷新 last_progress_at 与 locked_at；空闲超时按它判活）。"""
        nowTs = float(now if now is not None else time.time())
        with self._lock:
            cur = self._conn.execute(
                "UPDATE evolution_jobs SET last_progress_at=?, locked_at=?, updated_at=?"
                " WHERE id=? AND status='running' AND lease_token=?",
                (nowTs, nowTs, nowTs, jobId, leaseToken),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def complete(
        self, jobId: str, leaseToken: str, result: Optional[Dict[str, Any]] = None
    ) -> bool:
        return self._setStatus(jobId, leaseToken, "done", result=result, error=None)

    def fail(self, jobId: str, leaseToken: str, error: str) -> bool:
        """失败：attempts<max → failed_retryable（可再 claim），否则终态 failed 并进 DLQ。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT attempts, agent_id, neuser_id, user_id, chat_scope FROM evolution_jobs"
                " WHERE id=? AND status='running' AND lease_token=?",
                (jobId, leaseToken),
            ).fetchone()
            if row is None:
                return False
            attempts = int(row["attempts"])
            scoped = any(row[key] for key in ("agent_id", "neuser_id", "user_id", "chat_scope"))
            if attempts < self.max_attempts:
                delay = min(1800.0, 5.0 * (2 ** max(0, attempts - 1))) if scoped else 0.0
                return self._setStatus(
                    jobId, leaseToken, "failed_retryable", result=None, error=str(error)[:500],
                    next_run_at=time.time() + delay,
                )
            nowTs = time.time()
            ok = self._setStatus(
                jobId, leaseToken, "failed", result=None, error=str(error)[:500],
                next_run_at=0.0, poison=True,
                dlq_reason="max_attempts_exceeded", dlq_at=nowTs,
            )
            if ok:
                self._auditDlq(jobId, "max_attempts_exceeded", str(error)[:200])
            return ok

    def _auditDlq(self, jobId: str, reason: str, errorPreview: str = "") -> None:
        """HS-18：poison 进 DLQ 写审计（fail-soft，不静默丢）。"""
        try:
            from neurova.security.audit_logger import (
                AuditEventType,
                AuditLogEntry,
                AuditSeverity,
                get_audit_logger,
            )

            get_audit_logger().log(
                AuditLogEntry(
                    event_type=AuditEventType.SYSTEM_EVENT,
                    severity=AuditSeverity.HIGH,
                    user_id="system",
                    action=f"q1_dlq_poison: {jobId}",
                    details={
                        "job_id": str(jobId),
                        "reason": str(reason),
                        "error": str(errorPreview)[:200],
                    },
                    resource_type="evolution_job",
                    resource_id=str(jobId),
                )
            )
        except Exception as exc:  # noqa: BLE001 - 审计失败不阻断队列状态机
            logger.warning("Q1 DLQ 审计记录失败（不阻断）: %s", exc)

    def _setStatus(
        self,
        jobId: str,
        leaseToken: str,
        status: str,
        result: Optional[Dict[str, Any]],
        error: Optional[str],
        *,
        next_run_at: float = 0.0,
        poison: bool = False,
        dlq_reason: str = "",
        dlq_at: Optional[float] = None,
        timeout_reason: Optional[str] = None,
    ) -> bool:
        assert status in _STATUS, f"非法作业状态: {status}"
        with self._lock:
            sets = [
                "status=?", "result_json=?", "error=?",
                "locked_by=NULL", "locked_at=NULL", "lease_token=NULL",
                "next_run_at=?", "updated_at=?",
            ]
            params: List[Any] = [
                status,
                json.dumps(result or {}, ensure_ascii=False, default=str),
                error,
                next_run_at,
                time.time(),
            ]
            if poison:
                sets.extend(["poison=1", "dlq_reason=?", "dlq_at=?"])
                params.extend([str(dlq_reason or ""), dlq_at if dlq_at is not None else time.time()])
            if timeout_reason is not None:
                sets.append("timeout_reason=?")
                params.append(str(timeout_reason))
            params.extend([jobId, leaseToken])
            cur = self._conn.execute(
                "UPDATE evolution_jobs SET " + ", ".join(sets)
                + " WHERE id=? AND status='running' AND lease_token=?",
                params,
            )
            self._conn.commit()
            return cur.rowcount == 1

    def recover_stale(
        self,
        lease_seconds: Optional[int] = None,
        *,
        now: Optional[float] = None,
        idle_timeout_seconds: Optional[float] = None,
    ) -> int:
        """崩溃/超时恢复：区分绝对超时 / 租约过期 / 空闲无进展超时。

        - 绝对超时：``absolute_deadline_at <= now``；
        - 租约过期：``locked_at < now - lease``（含 locked_at 空）；
        - 空闲超时：配置了 idle_timeout 且 ``last_progress_at < now - idle_timeout``；
        - 达 max_attempts 上限者不无限重试：poison 进 DLQ（failed）并写审计。
        """
        lease = lease_seconds or self.lease_seconds
        idleDefault = (
            idle_timeout_seconds
            if idle_timeout_seconds is not None
            else self.idle_timeout_seconds
        )
        nowTs = float(now if now is not None else time.time())
        recovered = 0
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM evolution_jobs WHERE status='running'"
            ).fetchall()
            for row in rows:
                lockedAt = row["locked_at"]
                absDeadline = row["absolute_deadline_at"]
                rowIdle = (
                    row["idle_timeout_seconds"]
                    if row["idle_timeout_seconds"] is not None
                    else idleDefault
                )
                lastProgress = row["last_progress_at"] or lockedAt or row["updated_at"]
                reason = ""
                if absDeadline is not None and float(absDeadline) <= nowTs:
                    reason = "timeout_absolute"
                elif lockedAt is None or float(lockedAt) < nowTs - lease:
                    reason = "timeout_lease"
                elif (
                    rowIdle is not None
                    and float(rowIdle) > 0
                    and lastProgress is not None
                    and float(lastProgress) < nowTs - float(rowIdle)
                ):
                    reason = "timeout_idle"
                if not reason:
                    continue
                attempts = int(row["attempts"] or 0)
                if attempts >= self.max_attempts:
                    self._conn.execute(
                        "UPDATE evolution_jobs SET status='failed', locked_by=NULL,"
                        " locked_at=NULL, lease_token=NULL, updated_at=?, poison=1,"
                        " dlq_reason=?, dlq_at=?, timeout_reason=?,"
                        " error=COALESCE(NULLIF(error,''), ?) WHERE id=?",
                        (
                            nowTs, reason, nowTs, reason,
                            f"poison: {reason}", row["id"],
                        ),
                    )
                    self._conn.commit()
                    self._auditDlq(row["id"], reason, "stale job exceeded max_attempts")
                else:
                    self._conn.execute(
                        "UPDATE evolution_jobs SET status='failed_retryable', locked_by=NULL,"
                        " locked_at=NULL, lease_token=NULL, timeout_reason=?, updated_at=?"
                        " WHERE id=?",
                        (reason, nowTs, row["id"]),
                    )
                    self._conn.commit()
                recovered += 1
        if recovered:
            logger.info("进化作业租约恢复 %d 条", recovered)
        return recovered

    def recover_inflight(self, *, scope: Optional[tuple] = None, kind: Optional[str] = None) -> int:
        """启动恢复：作用域内所有 in-flight 行重置 pending，不增加 attempts。"""
        clauses = ["status='running'"]
        params: List[Any] = []
        if scope is not None:
            values = tuple(str(value or "") for value in scope)
            if len(values) != 4 or not all(values):
                raise ValueError("恢复作业必须提供完整作用域")
            clauses.append("agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?")
            params.extend(values)
        if kind:
            clauses.append("kind=?")
            params.append(str(kind))
        with self._lock:
            cur = self._conn.execute(
                "UPDATE evolution_jobs SET status='pending', locked_by=NULL, locked_at=NULL,"
                " lease_token=NULL, next_run_at=0, updated_at=? WHERE " + " AND ".join(clauses),
                (time.time(), *params),
            )
            self._conn.commit()
            return cur.rowcount

    def pendingScopes(self, *, kind: Optional[str] = None) -> List[tuple]:
        clauses = [
            "status IN ('pending','failed_retryable','running')",
            "agent_id<>'' AND neuser_id<>'' AND user_id<>'' AND chat_scope<>''",
        ]
        params: List[Any] = []
        if kind:
            clauses.append("kind=?")
            params.append(str(kind))
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT agent_id, neuser_id, user_id, chat_scope FROM evolution_jobs"
                " WHERE " + " AND ".join(clauses),
                params,
            ).fetchall()
        return [tuple(row[key] for key in ("agent_id", "neuser_id", "user_id", "chat_scope")) for row in rows]

    def checkpoint(self, jobId: str, leaseToken: str, key: str, value: Any) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT checkpoint_json FROM evolution_jobs"
                " WHERE id=? AND status='running' AND lease_token=?",
                (jobId, leaseToken),
            ).fetchone()
            if row is None:
                return False
            checkpoint = self._load_payload(row["checkpoint_json"])
            checkpoint[str(key)] = value
            nowTs = time.time()
            self._conn.execute(
                "UPDATE evolution_jobs SET checkpoint_json=?, last_progress_at=?, locked_at=?,"
                " updated_at=? WHERE id=?",
                (
                    json.dumps(checkpoint, ensure_ascii=False, default=str),
                    nowTs, nowTs, nowTs, jobId,
                ),
            )
            self._conn.commit()
            return True

    def list_dlq(
        self,
        *,
        scope: Optional[tuple] = None,
        kind: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """HS-18：死信作业列表（poison 达上限的 failed 行，按作用域/kind 过滤）。"""
        clauses = ["status='failed'", "(poison=1 OR dlq_at IS NOT NULL)"]
        params: List[Any] = []
        if scope is not None:
            values = tuple(str(v or "") for v in scope)
            if len(values) != 4 or not all(values):
                raise ValueError("读取 DLQ 必须提供完整作用域")
            clauses.append("agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?")
            params.extend(values)
        if kind:
            clauses.append("kind=?")
            params.append(str(kind))
        params.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM evolution_jobs WHERE " + " AND ".join(clauses)
                + " ORDER BY COALESCE(dlq_at, updated_at) DESC LIMIT ?",
                params,
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            out.append({
                "id": row["id"],
                "kind": row["kind"],
                "status": row["status"],
                "attempts": int(row["attempts"] or 0),
                "error": row["error"] or "",
                "dlq_reason": row["dlq_reason"] or "",
                "dlq_at": row["dlq_at"],
                "timeout_reason": row["timeout_reason"] or "",
                "scope": [
                    row["agent_id"], row["neuser_id"],
                    row["user_id"], row["chat_scope"],
                ],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            })
        return out

    def dlq_count(self, *, scope: Optional[tuple] = None, kind: Optional[str] = None) -> int:
        clauses = ["status='failed'", "(poison=1 OR dlq_at IS NOT NULL)"]
        params: List[Any] = []
        if scope is not None:
            values = tuple(str(v or "") for v in scope)
            if len(values) != 4 or not all(values):
                raise ValueError("统计 DLQ 必须提供完整作用域")
            clauses.append("agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?")
            params.extend(values)
        if kind:
            clauses.append("kind=?")
            params.append(str(kind))
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS c FROM evolution_jobs WHERE " + " AND ".join(clauses),
                params,
            ).fetchone()
        return int(row["c"] or 0) if row else 0

    def stats(self, *, scope: Optional[tuple] = None) -> Dict[str, Any]:
        """HS-18：队列运行态指标（深度/重试/DLQ/各状态与按 kind 分桶）。"""
        clauses: List[str] = []
        params: List[Any] = []
        if scope is not None:
            values = tuple(str(v or "") for v in scope)
            if len(values) != 4 or not all(values):
                raise ValueError("统计队列必须提供完整作用域")
            clauses.append("agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?")
            params.extend(values)
        sql = (
            "SELECT kind, status, attempts, poison, dlq_at FROM evolution_jobs"
            + (" WHERE " + " AND ".join(clauses) if clauses else "")
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()

        def _emptyBucket() -> Dict[str, int]:
            return {
                "pending": 0, "running": 0, "failed_retryable": 0,
                "done": 0, "failed": 0, "dlq": 0, "depth": 0, "retries": 0,
            }

        total = _emptyBucket()
        total["total"] = 0
        byKind: Dict[str, Dict[str, int]] = {}
        for row in rows:
            kindKey = str(row["kind"] or "")
            bucket = byKind.setdefault(kindKey, _emptyBucket())
            status = str(row["status"] or "")
            attempts = int(row["attempts"] or 0)
            retries = max(0, attempts - 1)
            isDlq = status == "failed" and (int(row["poison"] or 0) == 1 or row["dlq_at"] is not None)
            for target in (total, bucket):
                if status in target:
                    target[status] += 1
                if status in ("pending", "failed_retryable"):
                    target["depth"] += 1
                target["retries"] += retries
                if isDlq:
                    target["dlq"] += 1
            total["total"] += 1
        return {
            "pending": total["pending"],
            "running": total["running"],
            "failed_retryable": total["failed_retryable"],
            "done": total["done"],
            "failed": total["failed"],
            "dlq": total["dlq"],
            "depth": total["depth"],
            "retries": total["retries"],
            "total": total["total"],
            "by_kind": byKind,
            "kind_slots": dict(self.kind_slots),
        }

    def get(self, jobId: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM evolution_jobs WHERE id=?", (jobId,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["payload"] = self._load_payload(out["payload_json"])
        out["result"] = self._load_payload(out["result_json"])
        return out

    def staleRunningJobs(self, lease_seconds: Optional[int] = None) -> List[Dict[str, Any]]:
        """卡死作业只读面：running 且租约已超时的作业（worker 崩溃遗留）。

        S4 driver dispatch_log 的可见性对应物：``recover_stale`` 负责修复，
        本读面负责让"有作业卡在 running"先被看见（age/attempts/locked_by
        随行）——看不见的卡死等于没有卡死。只读，不改任何状态。
        """
        lease = lease_seconds or self.lease_seconds
        cutoff = time.time() - lease
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, kind, locked_by, locked_at, attempts FROM evolution_jobs"
                " WHERE status='running' AND (locked_at IS NULL OR locked_at < ?)"
                " ORDER BY created_at ASC",
                (cutoff,),
            ).fetchall()
        now = time.time()
        out: List[Dict[str, Any]] = []
        for row in rows:
            lockedAt = row["locked_at"]
            out.append(
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "lockedBy": row["locked_by"] or "",
                    "attempts": int(row["attempts"]),
                    "ageSeconds": (
                        round(max(0.0, now - float(lockedAt)), 3)
                        if lockedAt is not None
                        else None
                    ),
                }
            )
        return out

    def pending_count(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) c FROM evolution_jobs WHERE status IN ('pending','failed_retryable')"
            ).fetchone()
            return int(row["c"]) if row else 0

    def _heartbeatLease(
        self,
        jobId: str,
        leaseToken: str,
        stopEvent: threading.Event,
        lostEvent: threading.Event,
    ) -> None:
        interval = max(0.05, self.lease_seconds / 3)
        while not stopEvent.wait(interval):
            try:
                renewed = self.renewLease(jobId, leaseToken)
            except Exception as e:  # noqa: BLE001 - 续租失败必须停止该 worker 的写回
                logger.warning("进化作业 %s 续租失败: %s", jobId, e)
                renewed = False
            if not renewed:
                lostEvent.set()
                return

    def _startLeaseHeartbeat(
        self, jobId: str, leaseToken: str
    ) -> tuple[threading.Event, threading.Event, threading.Thread]:
        stopEvent = threading.Event()
        lostEvent = threading.Event()
        thread = threading.Thread(
            target=self._heartbeatLease,
            args=(jobId, leaseToken, stopEvent, lostEvent),
            name=f"evolution-lease-{jobId}",
            daemon=True,
        )
        thread.start()
        return stopEvent, lostEvent, thread

    def _settleDrainedJob(
        self,
        job: Dict[str, Any],
        lostLease: threading.Event,
        handlerError: Optional[Exception],
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        if lostLease.is_set():
            logger.warning("进化作业 %s 租约已失效，丢弃旧 worker 状态回写", job["id"])
            return
        if handlerError is None:
            if not self.complete(job["id"], job["lease_token"], result=result):
                logger.warning("进化作业 %s 完成回写前已失去租约", job["id"])
        elif not self.fail(job["id"], job["lease_token"], str(handlerError)):
            logger.warning("进化作业 %s 失败回写前已失去租约", job["id"])

    def drain(
        self,
        worker_id: str,
        handler: Callable[[Dict[str, Any]], Any],
        max_jobs: int = 5,
        *,
        scope: Optional[tuple] = None,
        kind: Optional[str] = None,
        recover: bool = True,
    ) -> int:
        """同步消费至多 max_jobs 条：handler 抛错记 fail（可重试），否则 complete。

        Returns: 实际处理条数（handler 消费 job['payload'] 与 job['kind']）。
        """
        processed = 0
        tried: List[str] = []
        if recover:
            self.recover_stale()
        while processed < max_jobs:
            job = self.claim(worker_id, exclude_ids=tuple(tried), scope=scope, kind=kind)
            if job is None:
                break
            tried.append(job["id"])
            processed += 1
            stopHeartbeat, lostLease, heartbeat = self._startLeaseHeartbeat(
                job["id"], job["lease_token"]
            )
            handlerError = None
            try:
                handler(job)
            except Exception as e:  # noqa: BLE001 - 单作业失败不影响队列其余
                handlerError = e
                logger.warning("进化作业 %s 处理失败: %s", job["id"], e)
            finally:
                stopHeartbeat.set()
                heartbeat.join()
            self._settleDrainedJob(job, lostLease, handlerError)
        return processed

    async def drainAsync(
        self,
        workerId: str,
        handler: Callable[[Dict[str, Any]], Awaitable[Any]],
        max_jobs: int = 5,
        *,
        scope: Optional[tuple] = None,
        kind: Optional[str] = None,
        recover: bool = True,
    ) -> int:
        """异步消费入口；与同步 drain 共用租约心跳和 fencing 终态写回。"""
        processed = 0
        tried: List[str] = []
        if recover:
            self.recover_stale()
        while processed < max_jobs:
            job = self.claim(workerId, exclude_ids=tuple(tried), scope=scope, kind=kind)
            if job is None:
                break
            tried.append(job["id"])
            processed += 1
            stopHeartbeat, lostLease, heartbeat = self._startLeaseHeartbeat(
                job["id"], job["lease_token"]
            )
            handlerError = None
            handlerResult = None
            try:
                handlerResult = await handler(job)
            except Exception as e:  # noqa: BLE001 - 单作业失败不影响队列其余
                handlerError = e
                logger.warning("进化作业 %s 处理失败: %s", job["id"], e)
            finally:
                stopHeartbeat.set()
                heartbeat.join()
            self._settleDrainedJob(
                job,
                lostLease,
                handlerError,
                result=handlerResult if isinstance(handlerResult, dict) else None,
            )
        return processed

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    @staticmethod
    def _load_payload(raw: str) -> Dict[str, Any]:
        try:
            data = json.loads(raw or "{}")
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}


# 单例工厂（AGENTS.md 生命周期约定）
_queue_singleton: Optional[EvolutionJobQueue] = None


@lazySingleton("_queue_singleton")
def get_evolution_job_queue(db_path: Optional[Path] = None) -> EvolutionJobQueue:
    return EvolutionJobQueue(db_path=db_path)


def reset_evolution_job_queue() -> None:
    """测试隔离：关闭并重置单例。"""
    global _queue_singleton
    if _queue_singleton is not None:
        _queue_singleton.close()
    _queue_singleton = None
