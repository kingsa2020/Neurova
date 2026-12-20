# -*- coding: utf-8 -*-
"""记忆操作记录（HS-17）：写/巩固/刷新/召回的 typed outcome 账本。

- 独立 SQLite 迁移域 ``memory_operations``（v1）：表 ``memory_operations``
  （operation_id / operation / outcome / reason / duration_ms / 四元作用域 / created_at）；
  库路径 ``dataPath("memory", "memory_operations.db")``，env ``NEUROVA_MEMORY_OPLOG_DB`` 可覆盖；
- 封闭枚举单源：operation ∈ write/consolidate/refresh/recall；
  outcome ∈ ok/skipped/fallback/failed；
- 不存原文：reason 只收短代码并过单源 `sanitizeSensitive`；写失败/降级（failed/fallback）
  同步落仓内审计单源（security.audit_logger，fail-soft）；
- 开关 ``NEUROVA_MEMORY_OPLOG`` 未设即 on（显式 0/false/off/no/disabled 关闭）。
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.data_root import dataPath
from neurova.core.db_migration import migrate as applyMigrations, register_migration
from neurova.core.logger import get_logger

logger = get_logger(__name__)

_DOMAIN = "memory_operations"

OPERATION_WRITE = "write"
OPERATION_CONSOLIDATE = "consolidate"
OPERATION_REFRESH = "refresh"
OPERATION_RECALL = "recall"
VALID_OPERATIONS: Tuple[str, ...] = (
    OPERATION_WRITE, OPERATION_CONSOLIDATE, OPERATION_REFRESH, OPERATION_RECALL,
)

OUTCOME_OK = "ok"
OUTCOME_SKIPPED = "skipped"
OUTCOME_FALLBACK = "fallback"
OUTCOME_FAILED = "failed"
VALID_OUTCOMES: Tuple[str, ...] = (
    OUTCOME_OK, OUTCOME_SKIPPED, OUTCOME_FALLBACK, OUTCOME_FAILED,
)

OPERATION_LOG_ENV = "NEUROVA_MEMORY_OPLOG"
OPERATION_LOG_DB_ENV = "NEUROVA_MEMORY_OPLOG_DB"
OPERATION_MAX_PER_SCOPE = 1000
_OFF_VALUES = ("0", "false", "off", "no", "disabled")
_REASON_MAX_CHARS = 200

_TABLE_SQL = """CREATE TABLE IF NOT EXISTS memory_operations (
    operation_id TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    duration_ms REAL NOT NULL DEFAULT 0,
    agent_id TEXT NOT NULL DEFAULT 'default',
    neuser_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT 'default',
    chat_scope TEXT NOT NULL DEFAULT 'direct',
    created_at REAL NOT NULL
)"""
_INDEX_SCOPE_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_mem_ops_scope_created"
    " ON memory_operations(agent_id, neuser_id, user_id, chat_scope, created_at)"
)
_INDEX_CREATED_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_mem_ops_created ON memory_operations(created_at)"
)
_INDEX_OP_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_mem_ops_op_outcome"
    " ON memory_operations(operation, outcome)"
)


def ensureMemoryOperationsSchema(conn: sqlite3.Connection) -> None:
    """幂等建表（逐条 execute，禁止 executescript 破坏迁移事务）。"""
    conn.execute(_TABLE_SQL)
    conn.execute(_INDEX_SCOPE_SQL)
    conn.execute(_INDEX_CREATED_SQL)
    conn.execute(_INDEX_OP_SQL)


register_migration(1, ensureMemoryOperationsSchema, domain=_DOMAIN)


def memoryOperationLogEnabled() -> bool:
    raw = str(os.environ.get(OPERATION_LOG_ENV, "") or "").strip().lower()
    if not raw:
        return True
    return raw not in _OFF_VALUES


def validateOperation(operation: str) -> str:
    value = str(operation or "").strip().lower()
    if value not in VALID_OPERATIONS:
        raise ValueError(
            f"非法记忆操作 operation={operation!r}，可选值 {list(VALID_OPERATIONS)}"
        )
    return value


def validateOutcome(outcome: str) -> str:
    value = str(outcome or "").strip().lower()
    if value not in VALID_OUTCOMES:
        raise ValueError(
            f"非法记忆操作 outcome={outcome!r}，可选值 {list(VALID_OUTCOMES)}"
        )
    return value


def sanitizeOperationReason(reason: Any) -> str:
    text = str(reason or "").strip()
    if not text:
        return ""
    from neurova.security.sensitive_info import sanitizeSensitive

    safe = sanitizeSensitive(text, token="***")
    return safe[:_REASON_MAX_CHARS]


def _normalizeScope(scope: Any) -> Tuple[str, str, str, str]:
    if scope is None:
        return ("default", "default", "default", "direct")
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


class MemoryOperationLogStore:
    """记忆操作账本的持久存储（作用域过滤读 + 聚合 + 每作用域上限清理）。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._path = db_path or os.environ.get(OPERATION_LOG_DB_ENV) or dataPath(
            "memory", "memory_operations.db"
        )
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if self._path != ":memory:":
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
        applyMigrations(self._conn, _DOMAIN)

    @property
    def db_path(self) -> str:
        return self._path

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def record(
        self, operation: str, outcome: str, *, reason: Any = "", durationMs: Any = 0.0,
        scope: Any = None, now: Optional[float] = None,
    ) -> str:
        op = validateOperation(operation)
        out = validateOutcome(outcome)
        reasonSafe = sanitizeOperationReason(reason)
        try:
            duration = max(0.0, float(durationMs or 0.0))
        except (TypeError, ValueError):
            duration = 0.0
        scopeTuple = _normalizeScope(scope)
        created = float(now if now is not None else time.time())
        opId = f"op_{uuid.uuid4().hex[:16]}"
        with self._lock:
            self._conn.execute(
                "INSERT INTO memory_operations ("
                " operation_id, operation, outcome, reason, duration_ms,"
                " agent_id, neuser_id, user_id, chat_scope, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (opId, op, out, reasonSafe, duration, *scopeTuple, created),
            )
            self._trimScopeLocked(scopeTuple)
            self._conn.commit()
        return opId

    def _trimScopeLocked(self, scope: Tuple[str, str, str, str]) -> None:
        rows = self._conn.execute(
            "SELECT operation_id FROM memory_operations"
            " WHERE agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?"
            " ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?",
            (*scope, OPERATION_MAX_PER_SCOPE),
        ).fetchall()
        if not rows:
            return
        ids = [row[0] for row in rows]
        self._conn.executemany(
            "DELETE FROM memory_operations WHERE operation_id=?", [(i,) for i in ids]
        )

    def listEntries(
        self, scope: Any = None, *, operation: Optional[str] = None,
        outcome: Optional[str] = None, limit: int = 50,
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM memory_operations WHERE 1=1"
        params: List[Any] = []
        if scope is not None:
            scopeTuple = _normalizeScope(scope)
            sql += (
                " AND agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?"
            )
            params.extend(scopeTuple)
        if operation:
            op = validateOperation(operation)
            sql += " AND operation=?"
            params.append(op)
        if outcome:
            out = validateOutcome(outcome)
            sql += " AND outcome=?"
            params.append(out)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._rowToDict(row) for row in rows]

    def aggregate(self, scope: Any = None) -> Dict[str, Any]:
        where = ""
        params: List[Any] = []
        if scope is not None:
            scopeTuple = _normalizeScope(scope)
            where = " WHERE agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?"
            params.extend(scopeTuple)
        with self._lock:
            rows = self._conn.execute(
                "SELECT operation, outcome, COUNT(*), AVG(duration_ms), MAX(duration_ms)"
                " FROM memory_operations" + where + " GROUP BY operation, outcome",
                params,
            ).fetchall()
        byOperation: Dict[str, Dict[str, Any]] = {}
        total = 0
        for op, outcome, count, avgDuration, maxDuration in rows:
            total += int(count)
            entry = byOperation.setdefault(op, {
                "calls": 0, "ok": 0, "skipped": 0, "fallback": 0, "failed": 0,
                "avg_duration_ms": 0.0, "max_duration_ms": 0.0,
            })
            entry["calls"] += int(count)
            entry[outcome] = entry.get(outcome, 0) + int(count)
            entry["max_duration_ms"] = max(entry["max_duration_ms"], float(maxDuration or 0.0))
            entry["avg_duration_ms"] = round(float(avgDuration or 0.0), 3)
        return {"total": total, "by_operation": byOperation}

    @staticmethod
    def _rowToDict(row: sqlite3.Row) -> Dict[str, Any]:
        scope = [row["agent_id"], row["neuser_id"], row["user_id"], row["chat_scope"]]
        return {
            "operation_id": row["operation_id"],
            "operation": row["operation"],
            "outcome": row["outcome"],
            "reason": row["reason"],
            "duration_ms": float(row["duration_ms"] or 0.0),
            "agent_id": row["agent_id"],
            "neuser_id": row["neuser_id"],
            "user_id": row["user_id"],
            "chat_scope": row["chat_scope"],
            "scope": scope,
            "created_at": float(row["created_at"] or 0.0),
        }


_store_instance: Optional[MemoryOperationLogStore] = None
_store_lock = threading.RLock()


def getMemoryOperationLogStore(db_path: Optional[str] = None) -> MemoryOperationLogStore:
    """DCL 懒创建单例（显式 db_path 时返回独立实例，不污染单例）。"""
    global _store_instance
    if db_path is not None:
        return MemoryOperationLogStore(db_path)
    if _store_instance is None:
        with _store_lock:
            if _store_instance is None:
                _store_instance = MemoryOperationLogStore()
    return _store_instance


def resetMemoryOperationLogStore() -> None:
    global _store_instance
    with _store_lock:
        if _store_instance is not None:
            _store_instance.close()
        _store_instance = None


def _auditOperation(operation: str, outcome: str, reason: str,
                    durationMs: float, scope: Tuple[str, str, str, str]) -> None:
    try:
        from neurova.security.audit_logger import (
            AuditEventType,
            AuditSeverity,
            log_audit,
        )

        ok = log_audit(
            AuditEventType.SECURITY_EVENT,
            AuditSeverity.MEDIUM,
            user_id=str(scope[2] or ""),
            action=f"memory_operation.{outcome}",
            details={
                "operation": operation,
                "outcome": outcome,
                "reason": reason,
                "duration_ms": round(float(durationMs or 0.0), 3),
                "scope": list(scope),
            },
            resource_type="memory",
        )
        if not ok:
            logger.error("记忆操作审计未落库: operation=%s outcome=%s", operation, outcome)
    except Exception as exc:  # noqa: BLE001 - 审计异常不阻断操作记录
        logger.error("记忆操作审计异常: %s", exc)


def recordMemoryOperation(
    operation: str, outcome: str, *, reason: Any = "", durationMs: Any = 0.0,
    scope: Any = None, db_path: Optional[str] = None, now: Optional[float] = None,
    audit: bool = True,
) -> bool:
    """记录一条记忆操作（fail-soft：账本故障不阻断主链路；非法枚举显式抛错）。"""
    op = validateOperation(operation)
    out = validateOutcome(outcome)
    if not memoryOperationLogEnabled():
        return False
    reasonSafe = sanitizeOperationReason(reason)
    try:
        duration = max(0.0, float(durationMs or 0.0))
    except (TypeError, ValueError):
        duration = 0.0
    scopeTuple = _normalizeScope(scope)
    try:
        store = getMemoryOperationLogStore(db_path)
        store.record(
            op, out, reason=reasonSafe, durationMs=duration, scope=scopeTuple, now=now,
        )
    except Exception as exc:  # noqa: BLE001 - 操作账本故障不阻断主链路
        logger.warning("记忆操作记录失败（不阻断主链路）: %s", exc)
        return False
    if audit and out in (OUTCOME_FALLBACK, OUTCOME_FAILED):
        _auditOperation(op, out, reasonSafe, duration, scopeTuple)
    return True