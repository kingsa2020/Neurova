# -*- coding: utf-8 -*-
"""HS-13 合并复核队列持久化与作用域化（单一事实源，R6/R8）。

取代原 ``SleepConsolidation._merge_review_queue`` 进程内存列表与 JSON 旁路落盘：
- 与主记忆库同驻 SQLite（``manager_storage`` memory 域 v15 additive 迁移）；
- 强制四元作用域列（``agent_id, neuser_id, user_id, chat_scope``）隔离；
- 按 ``(scope, merge_id)`` 幂等入队，同 ``(scope)`` 内按 ``temperature_var DESC`` 排序；
- Q1 租约语义：``claim`` 原子认领（``BEGIN IMMEDIATE`` + ``retry_count``）、未过期互斥、
  过期自动回收/跨重启接管、``releaseLease`` 仅持有者释放；
- 决议幂等：同结论重复 resolve 返回原记录不改 ``decided_at``，不同结论冲突显式抛 ``ValueError``。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from neurova.cognitive_layers.memory_layer.entity_normalization import (
    ScopeTuple,
    normalizeScope,
)
from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 每作用域队列容量上限（与原 MERGE_REVIEW_QUEUE_MAX 同口径）
MERGE_REVIEW_QUEUE_MAX = 200

#: 默认 Q1 租约时长（秒）
DEFAULT_LEASE_TTL_SECONDS = 60.0

_SCOPE_COLUMNS = ("agent_id", "neuser_id", "user_id", "chat_scope")


def ensureMergeReviewQueueSchema(conn: sqlite3.Connection) -> None:
    """建 merge_review_queue 表与作用域索引（memory 域 v15 与独立库共用单源）。"""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS merge_review_queue (
            review_id TEXT PRIMARY KEY,
            merge_id TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            neuser_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            chat_scope TEXT NOT NULL DEFAULT 'direct',
            status TEXT NOT NULL DEFAULT 'pending',
            resolution TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT 'temperature_variance',
            source_memories TEXT NOT NULL DEFAULT '[]',
            source_total INTEGER NOT NULL DEFAULT 0,
            merge_stats TEXT NOT NULL DEFAULT '{}',
            content_preview TEXT NOT NULL DEFAULT '',
            payload TEXT NOT NULL DEFAULT '{}',
            idempotency_key TEXT NOT NULL DEFAULT '',
            temperature_var REAL NOT NULL DEFAULT 0.0,
            lease_owner TEXT NOT NULL DEFAULT '',
            lease_expires REAL,
            retry_count INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            decided_at TEXT NOT NULL DEFAULT '',
            decided_by TEXT NOT NULL DEFAULT '',
            UNIQUE(agent_id, neuser_id, user_id, chat_scope, merge_id)
        )"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_merge_review_scope_status_var
           ON merge_review_queue(agent_id, neuser_id, user_id, chat_scope, status, temperature_var DESC)"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_merge_review_lease_expires
           ON merge_review_queue(status, lease_expires)"""
    )


def _scopeWhere(scope: Optional[Iterable[str]]) -> tuple[str, List[Any]]:
    if scope is None:
        return "", []
    normalized = normalizeScope(scope)
    clause = " AND ".join(f"{col} = ?" for col in _SCOPE_COLUMNS)
    return clause, list(normalized)


def _rowToEntry(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        sourceMemories = json.loads(row["source_memories"] or "[]")
    except (TypeError, ValueError):
        sourceMemories = []
    try:
        mergeStats = json.loads(row["merge_stats"] or "{}")
    except (TypeError, ValueError):
        mergeStats = {}
    entry: Dict[str, Any] = {
        "review_id": str(row["review_id"] or ""),
        "merge_id": str(row["merge_id"] or ""),
        "agent_id": str(row["agent_id"] or ""),
        "neuser_id": str(row["neuser_id"] or ""),
        "user_id": str(row["user_id"] or ""),
        "chat_scope": str(row["chat_scope"] or "direct"),
        "timestamp": float(row["created_at"] or 0.0),
        "status": str(row["status"] or "pending"),
        "resolution": str(row["resolution"] or ""),
        "reason": str(row["reason"] or "temperature_variance"),
        "source_memories": sourceMemories if isinstance(sourceMemories, list) else [],
        "source_total": int(row["source_total"] or 0),
        "merge_stats": mergeStats if isinstance(mergeStats, dict) else {},
        "content_preview": str(row["content_preview"] or ""),
        "idempotency_key": str(row["idempotency_key"] or ""),
        "lease_owner": str(row["lease_owner"] or ""),
        "lease_expires": float(row["lease_expires"]) if row["lease_expires"] is not None else None,
        "retry_count": int(row["retry_count"] or 0),
        "decided_at": str(row["decided_at"] or ""),
        "decided_by": str(row["decided_by"] or ""),
    }
    try:
        extra = json.loads(row["payload"] or "{}")
    except (TypeError, ValueError):
        extra = {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            if key not in entry:
                entry[key] = value
    return entry


class MergeReviewQueueStore:
    """SQLite 持久化合并复核队列（支持跨连接/重启恢复、四元作用域与 Q1 租约）。"""

    def __init__(self, db_path: str = ":memory:") -> None:
        self._db_path = str(db_path or ":memory:")
        self._lock = threading.RLock()
        self._mem_conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        if self._db_path == ":memory:":
            if self._mem_conn is None:
                self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False)
                self._mem_conn.row_factory = sqlite3.Row
            return self._mem_conn
        conn = sqlite3.connect(self._db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _closeIfNeeded(self, conn: sqlite3.Connection) -> None:
        if conn is not self._mem_conn:
            conn.close()

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                if self._db_path != ":memory:":
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
                ensureMergeReviewQueueSchema(conn)
                conn.commit()
            finally:
                self._closeIfNeeded(conn)

    @property
    def db_path(self) -> str:
        return self._db_path

    def importLegacyEntries(self, entries: Iterable[Dict[str, Any]]) -> int:
        """一次性只读导入旧版 sleep_logs.json 残留队列（幂等，不覆盖既有 DB 行）。"""
        imported = 0
        with self._lock:
            conn = self._connect()
            try:
                for raw in entries or []:
                    if not isinstance(raw, dict):
                        continue
                    mergeId = str(raw.get("merge_id") or "").strip()
                    if not mergeId:
                        continue
                    scope = normalizeScope((
                        raw.get("agent_id") or "default",
                        raw.get("neuser_id") or "default",
                        raw.get("user_id") or "default",
                        raw.get("chat_scope") or "direct",
                    ))
                    reviewId = str(raw.get("review_id") or f"merge_review_{uuid.uuid4().hex[:12]}")
                    stats = raw.get("merge_stats") if isinstance(raw.get("merge_stats"), dict) else {}
                    tempVar = float(stats.get("temperatureVar") or 0.0)
                    createdAt = float(raw.get("timestamp") or time.time())
                    cur = conn.execute(
                        """INSERT OR IGNORE INTO merge_review_queue
                           (review_id, merge_id, agent_id, neuser_id, user_id, chat_scope,
                            status, resolution, reason, source_memories, source_total,
                            merge_stats, content_preview, payload, idempotency_key,
                            temperature_var, lease_owner, lease_expires, retry_count,
                            created_at, decided_at, decided_by)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            reviewId,
                            mergeId,
                            scope[0],
                            scope[1],
                            scope[2],
                            scope[3],
                            str(raw.get("status") or "pending"),
                            str(raw.get("resolution") or ""),
                            str(raw.get("reason") or "temperature_variance"),
                            json.dumps(list(raw.get("source_memories") or []), ensure_ascii=False),
                            int(raw.get("source_total") or len(raw.get("source_memories") or [])),
                            json.dumps(stats, ensure_ascii=False),
                            str(raw.get("content_preview") or "")[:200],
                            json.dumps({}, ensure_ascii=False),
                            str(raw.get("idempotency_key") or f"merge:{mergeId}"),
                            tempVar,
                            str(raw.get("lease_owner") or ""),
                            raw.get("lease_expires"),
                            int(raw.get("retry_count") or 0),
                            createdAt,
                            str(raw.get("decided_at") or raw.get("resolved_at") or ""),
                            str(raw.get("decided_by") or ""),
                        ),
                    )
                    if cur.rowcount > 0:
                        imported += 1
                conn.commit()
            finally:
                self._closeIfNeeded(conn)
        return imported

    def _trimScopeLocked(self, conn: sqlite3.Connection, scope: ScopeTuple) -> None:
        total = conn.execute(
            "SELECT COUNT(*) FROM merge_review_queue WHERE agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?",
            scope,
        ).fetchone()[0]
        overflow = int(total) - MERGE_REVIEW_QUEUE_MAX
        if overflow <= 0:
            return
        # 优先裁剪最旧已决议项，避免误丢 pending 未决项
        conn.execute(
            """DELETE FROM merge_review_queue WHERE review_id IN (
                   SELECT review_id FROM merge_review_queue
                   WHERE agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?
                   ORDER BY CASE WHEN status='resolved' THEN 0 ELSE 1 END, created_at ASC
                   LIMIT ?
               )""",
            (*scope, overflow),
        )

    def enqueue(
        self,
        entry: Dict[str, Any],
        *,
        scope: Iterable[str],
        idempotencyKey: str = "",
    ) -> Dict[str, Any]:
        """幂等入队：同 (scope, merge_id) 刷新未决项，已决议项不倒退回 pending。"""
        normalizedScope = normalizeScope(scope)
        mergeId = str(entry.get("merge_id") or "").strip()
        if not mergeId:
            raise ValueError("合并复核入队缺少 merge_id")
        stats = entry.get("merge_stats") if isinstance(entry.get("merge_stats"), dict) else {}
        tempVar = float(stats.get("temperatureVar") or 0.0)
        createdAt = float(entry.get("timestamp") or time.time())
        reviewId = str(entry.get("review_id") or f"merge_review_{mergeId}_{int(createdAt * 1000)}_{uuid.uuid4().hex[:6]}")
        idemKey = str(idempotencyKey or entry.get("idempotency_key") or f"merge:{mergeId}")
        sourceMemories = list(entry.get("source_memories") or [])
        sourceTotal = int(entry.get("source_total") or len(sourceMemories))
        reason = str(entry.get("reason") or "temperature_variance")
        preview = str(entry.get("content_preview") or "")[:200]
        knownKeys = {
            "review_id", "merge_id", "agent_id", "neuser_id", "user_id", "chat_scope",
            "timestamp", "status", "resolution", "reason", "source_memories",
            "source_total", "merge_stats", "content_preview",
        }
        extraPayload = {k: v for k, v in entry.items() if k not in knownKeys}

        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    """SELECT * FROM merge_review_queue
                       WHERE agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=? AND merge_id=?""",
                    (*normalizedScope, mergeId),
                ).fetchone()
                if existing is not None:
                    if str(existing["status"]) == "resolved":
                        return _rowToEntry(existing)
                    conn.execute(
                        """UPDATE merge_review_queue
                           SET reason=?, source_memories=?, source_total=?, merge_stats=?,
                               content_preview=?, payload=?, idempotency_key=?,
                               temperature_var=?, created_at=?
                           WHERE review_id=?""",
                        (
                            reason,
                            json.dumps(sourceMemories, ensure_ascii=False),
                            sourceTotal,
                            json.dumps(stats, ensure_ascii=False),
                            preview,
                            json.dumps(extraPayload, ensure_ascii=False),
                            idemKey,
                            tempVar,
                            createdAt,
                            existing["review_id"],
                        ),
                    )
                    conn.commit()
                    row = conn.execute(
                        "SELECT * FROM merge_review_queue WHERE review_id=?",
                        (existing["review_id"],),
                    ).fetchone()
                    return _rowToEntry(row)

                conn.execute(
                    """INSERT INTO merge_review_queue
                       (review_id, merge_id, agent_id, neuser_id, user_id, chat_scope,
                        status, resolution, reason, source_memories, source_total,
                        merge_stats, content_preview, payload, idempotency_key,
                        temperature_var, lease_owner, lease_expires, retry_count,
                        created_at, decided_at, decided_by)
                       VALUES (?, ?, ?, ?, ?, ?, 'pending', '', ?, ?, ?, ?, ?, ?, ?, ?, '', NULL, 0, ?, '', '')""",
                    (
                        reviewId,
                        mergeId,
                        normalizedScope[0],
                        normalizedScope[1],
                        normalizedScope[2],
                        normalizedScope[3],
                        reason,
                        json.dumps(sourceMemories, ensure_ascii=False),
                        sourceTotal,
                        json.dumps(stats, ensure_ascii=False),
                        preview,
                        json.dumps(extraPayload, ensure_ascii=False),
                        idemKey,
                        tempVar,
                        createdAt,
                    ),
                )
                self._trimScopeLocked(conn, normalizedScope)
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM merge_review_queue WHERE review_id=?",
                    (reviewId,),
                ).fetchone()
                return _rowToEntry(row)
            finally:
                self._closeIfNeeded(conn)

    def get(
        self, reviewId: str, *, scope: Optional[Iterable[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        where, params = _scopeWhere(scope)
        sql = "SELECT * FROM merge_review_queue WHERE review_id = ?"
        args: List[Any] = [str(reviewId or "")]
        if where:
            sql += f" AND {where}"
            args.extend(params)
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(sql, args).fetchone()
                return _rowToEntry(row) if row is not None else None
            finally:
                self._closeIfNeeded(conn)

    def listEntries(
        self,
        *,
        scope: Optional[Iterable[str]] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        whereScope, scopeParams = _scopeWhere(scope)
        if whereScope:
            clauses.append(whereScope)
            params.extend(scopeParams)
        if status is not None:
            clauses.append("status = ?")
            params.append(str(status))
        sql = "SELECT * FROM merge_review_queue"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY temperature_var DESC, created_at ASC"
        lim = max(0, int(limit))
        off = max(0, int(offset))
        if lim > 0:
            sql += " LIMIT ? OFFSET ?"
            params.extend([lim, off])
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(sql, params).fetchall()
                return [_rowToEntry(r) for r in rows]
            finally:
                self._closeIfNeeded(conn)

    def statusOfMerge(
        self, mergeId: str, *, scope: Optional[Iterable[str]] = None,
    ) -> Optional[str]:
        whereScope, scopeParams = _scopeWhere(scope)
        sql = "SELECT status FROM merge_review_queue WHERE merge_id = ?"
        params: List[Any] = [str(mergeId or "")]
        if whereScope:
            sql += f" AND {whereScope}"
            params.extend(scopeParams)
        sql += " LIMIT 1"
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(sql, params).fetchone()
                return str(row["status"]) if row is not None else None
            finally:
                self._closeIfNeeded(conn)

    def pendingMergeIds(self, *, scope: Optional[Iterable[str]] = None) -> Set[str]:
        whereScope, scopeParams = _scopeWhere(scope)
        sql = "SELECT merge_id FROM merge_review_queue WHERE status = 'pending'"
        params: List[Any] = []
        if whereScope:
            sql += f" AND {whereScope}"
            params.extend(scopeParams)
        with self._lock:
            conn = self._connect()
            try:
                return {str(r["merge_id"]) for r in conn.execute(sql, params).fetchall()}
            finally:
                self._closeIfNeeded(conn)

    def claim(
        self,
        reviewId: str,
        *,
        scope: Iterable[str],
        leaseOwner: str,
        leaseTtlSeconds: float = DEFAULT_LEASE_TTL_SECONDS,
        now: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Q1 租约认领：原子抢占未决且无有效租约的复核项，递增 retry_count。"""
        normalizedScope = normalizeScope(scope)
        owner = str(leaseOwner or "").strip()
        if not owner:
            raise ValueError("claim 必须提供非空 leaseOwner")
        nowTs = float(now if now is not None else time.time())
        expiresAt = nowTs + max(1.0, float(leaseTtlSeconds))
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """UPDATE merge_review_queue
                       SET lease_owner = ?, lease_expires = ?, retry_count = retry_count + 1
                       WHERE review_id = ?
                         AND agent_id = ? AND neuser_id = ? AND user_id = ? AND chat_scope = ?
                         AND status = 'pending'
                         AND (lease_owner = '' OR lease_expires IS NULL OR lease_expires <= ?)""",
                    (owner, expiresAt, str(reviewId or ""), *normalizedScope, nowTs),
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    return None
                row = conn.execute(
                    "SELECT * FROM merge_review_queue WHERE review_id = ?",
                    (str(reviewId or ""),),
                ).fetchone()
                conn.commit()
                return _rowToEntry(row) if row is not None else None
            finally:
                self._closeIfNeeded(conn)

    def releaseLease(
        self,
        reviewId: str,
        *,
        scope: Iterable[str],
        leaseOwner: str,
    ) -> bool:
        """主动释放租约（仅当前持有者可释放）。"""
        normalizedScope = normalizeScope(scope)
        owner = str(leaseOwner or "").strip()
        if not owner:
            return False
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """UPDATE merge_review_queue
                       SET lease_owner = '', lease_expires = NULL
                       WHERE review_id = ?
                         AND agent_id = ? AND neuser_id = ? AND user_id = ? AND chat_scope = ?
                         AND lease_owner = ?""",
                    (str(reviewId or ""), *normalizedScope, owner),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                self._closeIfNeeded(conn)

    def recoverExpiredLeases(
        self,
        *,
        scope: Optional[Iterable[str]] = None,
        now: Optional[float] = None,
    ) -> int:
        """回收过期租约（重启/崩溃恢复）。"""
        nowTs = float(now if now is not None else time.time())
        whereScope, scopeParams = _scopeWhere(scope)
        sql = (
            "UPDATE merge_review_queue SET lease_owner = '', lease_expires = NULL "
            "WHERE status = 'pending' AND lease_owner != '' AND lease_expires IS NOT NULL AND lease_expires <= ?"
        )
        params: List[Any] = [nowTs]
        if whereScope:
            sql += f" AND {whereScope}"
            params.extend(scopeParams)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(sql, params)
                conn.commit()
                return int(cur.rowcount or 0)
            finally:
                self._closeIfNeeded(conn)

    def resolve(
        self,
        reviewId: str,
        *,
        resolution: str = "accepted",
        decidedBy: str = "",
        scope: Optional[Iterable[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """幂等裁决：已同结论 resolved 直接返回原行；不同结论抛 ValueError。"""
        targetResolution = str(resolution or "accepted").strip() or "accepted"
        actor = str(decidedBy or "").strip()
        whereScope, scopeParams = _scopeWhere(scope)
        sql = "SELECT * FROM merge_review_queue WHERE review_id = ?"
        params: List[Any] = [str(reviewId or "")]
        if whereScope:
            sql += f" AND {whereScope}"
            params.extend(scopeParams)

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(sql, params).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                if str(row["status"]) == "resolved":
                    conn.rollback()
                    existingRes = str(row["resolution"] or "accepted")
                    if existingRes == targetResolution:
                        return _rowToEntry(row)
                    raise ValueError(
                        f"复核项 {reviewId} 已裁决为 {existingRes!r}，禁止覆盖为 {targetResolution!r}"
                    )
                decidedAt = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    """UPDATE merge_review_queue
                       SET status = 'resolved', resolution = ?, decided_at = ?, decided_by = ?,
                           lease_owner = '', lease_expires = NULL
                       WHERE review_id = ?""",
                    (targetResolution, decidedAt, actor, row["review_id"]),
                )
                updated = conn.execute(
                    "SELECT * FROM merge_review_queue WHERE review_id = ?",
                    (row["review_id"],),
                ).fetchone()
                conn.commit()
                return _rowToEntry(updated) if updated is not None else None
            finally:
                self._closeIfNeeded(conn)
