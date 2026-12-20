# -*- coding: utf-8 -*-
"""检索 trace 持久化与读面（HS-03）。

- 独立 SQLite 迁移域 ``memory_recall_traces``（``register_migration`` v1，additive）：
  表 ``recall_traces``（trace_id 主键 + 四元作用域列 + created_at + payload_json）；
  库路径 ``dataPath("memory", "recall_traces.db")``，env ``NEUROVA_RECALL_TRACE_DB`` 可覆盖；
- 默认仅存 metadata（查询短哈希，不存 query 原文、不存记忆正文；只存 final top 的
  id/分与各阶段 trace 节点）；保留期默认 7 天 + 每作用域上限（惰性清理）；
- 开关 ``NEUROVA_RECALL_TRACE_PERSIST`` 未设即 on，显式 ``0/false/off/no/disabled`` 关；
- 写入 fail-soft：落库失败只告警，不阻断召回（由调用方吞并留告警，见 neurova_recall）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from neurova.core.data_root import dataPath
from neurova.core.db_migration import migrate as applyMigrations, register_migration
from neurova.core.logger import get_logger

logger = get_logger(__name__)

_DOMAIN = "memory_recall_traces"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS recall_traces (
    trace_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL DEFAULT 'default',
    neuser_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT 'default',
    chat_scope TEXT NOT NULL DEFAULT 'direct',
    created_at REAL NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_recall_traces_scope_created
    ON recall_traces(agent_id, neuser_id, user_id, chat_scope, created_at);
CREATE INDEX IF NOT EXISTS idx_recall_traces_created
    ON recall_traces(created_at);
"""
register_migration(1, _SCHEMA, domain=_DOMAIN)

#: 保留期（天）与每作用域行数上限（惰性清理）
RECALL_TRACE_RETENTION_DAYS = 7
RECALL_TRACE_MAX_PER_SCOPE = 200
#: 持久化开关（未设=on）
RECALL_TRACE_ENV = "NEUROVA_RECALL_TRACE_PERSIST"
#: 库路径覆盖
RECALL_TRACE_DB_ENV = "NEUROVA_RECALL_TRACE_DB"

_OFF_VALUES = ("0", "false", "off", "no", "disabled")


def recallTracePersistEnabled() -> bool:
    raw = str(os.environ.get(RECALL_TRACE_ENV, "") or "").strip().lower()
    if not raw:
        return True
    return raw not in _OFF_VALUES


def queryFingerprint(query: str) -> str:
    """查询短哈希（16 hex，不落原文——默认隐私口径）。"""
    return hashlib.sha256(str(query or "").encode("utf-8")).hexdigest()[:16]


def _normalizeScope(scope: Any) -> tuple:
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


class RecallTraceStore:
    """检索 trace 的持久存储（作用域过滤读 + 惰性保留清理）。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._path = db_path or os.environ.get(RECALL_TRACE_DB_ENV) or dataPath(
            "memory", "recall_traces.db"
        )
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if self._path != ":memory:":
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except Exception:  # noqa: BLE001 - 非文件库无 WAL 概念
                pass
        applyMigrations(self._conn, _DOMAIN)

    @property
    def path(self) -> str:
        return str(self._path)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def record(
        self,
        *,
        scope: Any,
        payload: Dict[str, Any],
        trace_id: Optional[str] = None,
        now: Optional[float] = None,
        retention_days: float = RECALL_TRACE_RETENTION_DAYS,
        max_per_scope: int = RECALL_TRACE_MAX_PER_SCOPE,
    ) -> str:
        agentId, neuserId, userId, chatScope = _normalizeScope(scope)
        traceId = str(trace_id or f"tr_{uuid.uuid4().hex[:16]}")
        ts = float(now if now is not None else time.time())
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO recall_traces"
                " (trace_id, agent_id, neuser_id, user_id, chat_scope, created_at, payload_json)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    traceId, agentId, neuserId, userId, chatScope, ts,
                    json.dumps(payload or {}, ensure_ascii=False, default=str),
                ),
            )
            self._purgeLocked(
                now=ts, retention_days=retention_days, max_per_scope=max_per_scope,
                scope=(agentId, neuserId, userId, chatScope),
            )
        return traceId

    def _purgeLocked(
        self,
        *,
        now: float,
        retention_days: float,
        max_per_scope: int,
        scope: Optional[tuple] = None,
    ) -> None:
        cutoff = float(now) - max(0.0, float(retention_days)) * 86400.0
        self._conn.execute("DELETE FROM recall_traces WHERE created_at < ?", (cutoff,))
        if scope and int(max_per_scope) > 0:
            self._conn.execute(
                "DELETE FROM recall_traces WHERE agent_id=? AND neuser_id=? AND user_id=?"
                " AND chat_scope=? AND trace_id NOT IN ("
                " SELECT trace_id FROM recall_traces WHERE agent_id=? AND neuser_id=?"
                " AND user_id=? AND chat_scope=? ORDER BY created_at DESC LIMIT ?)",
                (*scope, *scope, int(max_per_scope)),
            )

    def purgeExpired(
        self,
        *,
        now: Optional[float] = None,
        retention_days: float = RECALL_TRACE_RETENTION_DAYS,
    ) -> int:
        ts = float(now if now is not None else time.time())
        cutoff = ts - max(0.0, float(retention_days)) * 86400.0
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM recall_traces WHERE created_at < ?", (cutoff,))
            return int(cur.rowcount or 0)

    def _rowToDict(self, row: sqlite3.Row) -> Dict[str, Any]:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (ValueError, TypeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return {
            "trace_id": row["trace_id"],
            "scope": [row["agent_id"], row["neuser_id"], row["user_id"], row["chat_scope"]],
            "created_at": row["created_at"],
            "payload": payload,
        }

    def get(self, trace_id: str, *, scope: Any = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recall_traces WHERE trace_id = ?", (str(trace_id),),
            ).fetchone()
        if row is None:
            return None
        item = self._rowToDict(row)
        if scope is not None and tuple(item["scope"]) != _normalizeScope(scope):
            return None
        return item

    def list(self, *, scope: Any, limit: int = 20) -> List[Dict[str, Any]]:
        agentId, neuserId, userId, chatScope = _normalizeScope(scope)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recall_traces WHERE agent_id=? AND neuser_id=?"
                " AND user_id=? AND chat_scope=? ORDER BY created_at DESC LIMIT ?",
                (agentId, neuserId, userId, chatScope, max(1, min(int(limit), 200))),
            ).fetchall()
        return [self._rowToDict(row) for row in rows]


_store: Optional[RecallTraceStore] = None
_store_lock = threading.RLock()


def getRecallTraceStore(dbPath: Optional[str] = None) -> RecallTraceStore:
    """进程级 trace 存储单例（DCL）。"""
    global _store
    instance = _store
    if instance is not None and dbPath is None:
        return instance
    with _store_lock:
        if _store is None:
            _store = RecallTraceStore(dbPath)
        return _store


def resetRecallTraceStore() -> None:
    global _store
    with _store_lock:
        if _store is not None:
            try:
                _store.close()
            except Exception:  # noqa: BLE001 - 关闭失败不阻断复位
                pass
        _store = None
