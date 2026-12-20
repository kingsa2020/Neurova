# -*- coding: utf-8 -*-
"""HS-16 统一 LLM 调用账本（默认 metadata-only，full opt-in 脱敏+保留期）。

职责：
- 账本表 ``llm_request_ledger``（memory 域 v16 迁移 + 独立库路径单源）；
- 默认只记 metadata（purpose/model/tokens_in/tokens_out/latency_ms/status/error_kind），
  **绝不落 prompt/reply 原文**；仅显式 ``NEUROVA_LLM_LEDGER_FULL=on/full/1/true`` 时
  opt-in 落脱敏后的 prompt/reply（复用 ``sensitive_info.sanitizeSensitive``），且 full
  内容 1 天后清理、metadata 行 7 天后清理；
- 四元作用域隔离（agent_id/neuser_id/user_id/chat_scope），读写聚合均只认当前作用域；
- 开关 ``NEUROVA_LLM_LEDGER`` 默认 on（显式 0/false/off/no/disabled 关闭不落库）；
- 所有写入 fail-soft：落库失败返回 None 并告警，绝不阻断业务主流程。
"""
from __future__ import annotations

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

#: 独立迁移域（与 recall_trace_store 同族；manager_storage memory 域 v16 亦引用同表 schema）
DOMAIN = "memory_llm_ledger"

_TABLE_SQL = """CREATE TABLE IF NOT EXISTS llm_request_ledger (
    request_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL DEFAULT 'default',
    neuser_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT 'default',
    chat_scope TEXT NOT NULL DEFAULT 'direct',
    purpose TEXT NOT NULL DEFAULT 'other',
    model TEXT NOT NULL DEFAULT '',
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'ok',
    error_kind TEXT NOT NULL DEFAULT '',
    prompt_json TEXT NOT NULL DEFAULT '',
    reply_json TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
)"""
_INDEX_SCOPE_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_llm_ledger_scope_created"
    " ON llm_request_ledger(agent_id, neuser_id, user_id, chat_scope, created_at)"
)
_INDEX_PURPOSE_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_llm_ledger_purpose_model_created"
    " ON llm_request_ledger(purpose, model, created_at)"
)
_INDEX_CREATED_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_llm_ledger_created"
    " ON llm_request_ledger(created_at)"
)
SCHEMA = ";\n".join((_TABLE_SQL, _INDEX_SCOPE_SQL, _INDEX_PURPOSE_SQL, _INDEX_CREATED_SQL)) + ";\n"
register_migration(1, SCHEMA, domain=DOMAIN)


def ensureLlmRequestLedgerSchema(conn: sqlite3.Connection) -> None:
    """幂等建表（逐条 execute，严禁 executescript 隐式 COMMIT 破坏迁移事务）。"""
    conn.execute(_TABLE_SQL)
    conn.execute(_INDEX_SCOPE_SQL)
    conn.execute(_INDEX_PURPOSE_SQL)
    conn.execute(_INDEX_CREATED_SQL)


#: 开关 / 路径环境变量
LLM_LEDGER_ENV = "NEUROVA_LLM_LEDGER"
LLM_LEDGER_FULL_ENV = "NEUROVA_LLM_LEDGER_FULL"
LLM_LEDGER_DB_ENV = "NEUROVA_LLM_LEDGER_DB"

#: 保留与清理单源常量
LLM_LEDGER_RETENTION_DAYS = 7.0
LLM_LEDGER_FULL_RETENTION_DAYS = 1.0
LLM_LEDGER_MAX_PER_SCOPE = 500

#: purpose 封闭词表
PURPOSE_DISTILL = "distill"
PURPOSE_DISTILL_REWRITE = "distill_rewrite"
PURPOSE_SLEEP_INDUCTION = "sleep_induction"
PURPOSE_RERANK = "rerank"
PURPOSE_STANDING_SYNTHESIS = "standing_synthesis"
PURPOSE_REFLECT = "reflect"
PURPOSE_OTHER = "other"

#: 状态与错误分类封闭词表
STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

ERROR_KIND_TIMEOUT = "timeout"
ERROR_KIND_RATE_LIMIT = "rate_limit"
ERROR_KIND_AUTH = "auth"
ERROR_KIND_NETWORK = "network"
ERROR_KIND_PARSE = "parse"
ERROR_KIND_PROVIDER = "provider"
ERROR_KIND_UNKNOWN = "unknown"

_OFF_VALUES = ("0", "false", "off", "no", "disabled")
_TRUE_VALUES = ("1", "true", "on", "full", "yes")

#: 聚合维度封闭词表
GROUP_BY_MODEL = "model"
GROUP_BY_PURPOSE = "purpose"
GROUP_BY_DAY = "day"
GROUP_BY_VALUES = (GROUP_BY_MODEL, GROUP_BY_PURPOSE, GROUP_BY_DAY)


def llmLedgerEnabled() -> bool:
    """账本开关：未设默认 on，显式假值关闭。"""
    raw = str(os.environ.get(LLM_LEDGER_ENV, "") or "").strip().lower()
    if not raw:
        return True
    return raw not in _OFF_VALUES


def llmLedgerFullEnabled() -> bool:
    """full 内容 opt-in 开关：默认 off（绝不落原文）。"""
    raw = str(os.environ.get(LLM_LEDGER_FULL_ENV, "") or "").strip().lower()
    return raw in _TRUE_VALUES


def llmLedgerDbPath() -> str:
    return os.environ.get(LLM_LEDGER_DB_ENV) or dataPath("memory", "llm_ledger.db")


def _normalizeScope(scope: Any) -> tuple:
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


def _sanitizeText(text: Any) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    try:
        from neurova.security.sensitive_info import sanitizeSensitive

        return sanitizeSensitive(raw)
    except Exception as e:  # noqa: BLE001 - 脱敏基建异常时宁可留空也不泄原文
        logger.warning("LLM 账本脱敏失败（不落原文）: %s", e)
        return "[REDACTED]"


def classifyLlmError(exc: Any) -> str:
    """单源错误分类：把异常归入封闭词表（timeout/rate_limit/auth/network/parse/provider/unknown）。"""
    if exc is None:
        return ""
    if isinstance(exc, (TimeoutError,)):
        return ERROR_KIND_TIMEOUT
    if isinstance(exc, ConnectionError):
        return ERROR_KIND_NETWORK
    if isinstance(exc, json.JSONDecodeError):
        return ERROR_KIND_PARSE
    text = f"{type(exc).__name__}: {exc}".lower()
    if "timeout" in text or "timed out" in text or "deadline" in text:
        return ERROR_KIND_TIMEOUT
    if "429" in text or "rate limit" in text or "too many requests" in text or "quota" in text:
        return ERROR_KIND_RATE_LIMIT
    if "401" in text or "403" in text or "unauthorized" in text or "forbidden" in text or "api key" in text:
        return ERROR_KIND_AUTH
    if "connection" in text or "network" in text or "dns" in text or "unreachable" in text:
        return ERROR_KIND_NETWORK
    if "json" in text or "parse" in text or "decode" in text:
        return ERROR_KIND_PARSE
    if "provider" in text or "502" in text or "503" in text or "500" in text:
        return ERROR_KIND_PROVIDER
    return ERROR_KIND_UNKNOWN


class LlmRequestLedgerStore:
    """LLM 调用账本持久存储（作用域隔离 + 默认 metadata-only + 惰性保留清理）。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._path = db_path or llmLedgerDbPath()
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if self._path != ":memory:":
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except Exception:  # noqa: BLE001
                pass
        applyMigrations(self._conn, DOMAIN)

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
        purpose: str,
        model: str = "",
        tokens_in: int = 0,
        tokens_out: int = 0,
        latency_ms: float = 0.0,
        status: str = STATUS_OK,
        error_kind: str = "",
        prompt: Optional[str] = None,
        reply: Optional[str] = None,
        request_id: Optional[str] = None,
        now: Optional[float] = None,
        retention_days: float = LLM_LEDGER_RETENTION_DAYS,
        full_retention_days: float = LLM_LEDGER_FULL_RETENTION_DAYS,
        max_per_scope: int = LLM_LEDGER_MAX_PER_SCOPE,
    ) -> Dict[str, Any]:
        agentId, neuserId, userId, chatScope = _normalizeScope(scope)
        reqId = str(request_id or f"llm_{uuid.uuid4().hex[:16]}")
        ts = float(now if now is not None else time.time())
        fullEnabled = llmLedgerFullEnabled()
        promptJson = json.dumps(_sanitizeText(prompt), ensure_ascii=False) if (fullEnabled and prompt) else ""
        replyJson = json.dumps(_sanitizeText(reply), ensure_ascii=False) if (fullEnabled and reply) else ""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO llm_request_ledger"
                " (request_id, agent_id, neuser_id, user_id, chat_scope, purpose, model,"
                "  tokens_in, tokens_out, latency_ms, status, error_kind, prompt_json, reply_json, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    reqId, agentId, neuserId, userId, chatScope,
                    str(purpose or PURPOSE_OTHER), str(model or ""),
                    int(tokens_in or 0), int(tokens_out or 0), float(latency_ms or 0.0),
                    str(status or STATUS_OK), str(error_kind or ""),
                    promptJson, replyJson, ts,
                ),
            )
            self._purgeLocked(
                now=ts,
                retention_days=retention_days,
                full_retention_days=full_retention_days,
                max_per_scope=max_per_scope,
                scope=(agentId, neuserId, userId, chatScope),
            )
        return {
            "request_id": reqId,
            "scope": [agentId, neuserId, userId, chatScope],
            "purpose": str(purpose or PURPOSE_OTHER),
            "model": str(model or ""),
            "tokens_in": int(tokens_in or 0),
            "tokens_out": int(tokens_out or 0),
            "latency_ms": float(latency_ms or 0.0),
            "status": str(status or STATUS_OK),
            "error_kind": str(error_kind or ""),
            "prompt": "" if not fullEnabled else _sanitizeText(prompt),
            "reply": "" if not fullEnabled else _sanitizeText(reply),
            "created_at": ts,
        }

    def _purgeLocked(
        self,
        *,
        now: float,
        retention_days: float,
        full_retention_days: float,
        max_per_scope: int,
        scope: Optional[tuple] = None,
    ) -> int:
        ts = float(now)
        rowCutoff = ts - max(0.0, float(retention_days)) * 86400.0
        fullCutoff = ts - max(0.0, float(full_retention_days)) * 86400.0
        removed = 0
        cur = self._conn.execute("DELETE FROM llm_request_ledger WHERE created_at < ?", (rowCutoff,))
        removed += int(cur.rowcount or 0)
        cur2 = self._conn.execute(
            "UPDATE llm_request_ledger SET prompt_json='', reply_json=''"
            " WHERE created_at < ? AND (prompt_json != '' OR reply_json != '')",
            (fullCutoff,),
        )
        removed += int(cur2.rowcount or 0)
        if scope and int(max_per_scope) > 0:
            cur3 = self._conn.execute(
                "DELETE FROM llm_request_ledger WHERE agent_id=? AND neuser_id=? AND user_id=?"
                " AND chat_scope=? AND request_id NOT IN ("
                " SELECT request_id FROM llm_request_ledger WHERE agent_id=? AND neuser_id=?"
                " AND user_id=? AND chat_scope=? ORDER BY created_at DESC LIMIT ?)",
                (*scope, *scope, int(max_per_scope)),
            )
            removed += int(cur3.rowcount or 0)
        return removed

    def pruneExpired(
        self,
        *,
        now: Optional[float] = None,
        retention_days: float = LLM_LEDGER_RETENTION_DAYS,
        full_retention_days: float = LLM_LEDGER_FULL_RETENTION_DAYS,
    ) -> int:
        ts = float(now if now is not None else time.time())
        with self._lock, self._conn:
            return self._purgeLocked(
                now=ts,
                retention_days=retention_days,
                full_retention_days=full_retention_days,
                max_per_scope=0,
            )

    def _rowToDict(self, row: sqlite3.Row) -> Dict[str, Any]:
        def _decode(raw: Any) -> str:
            if not raw:
                return ""
            try:
                return str(json.loads(raw))
            except (ValueError, TypeError):
                return str(raw)

        return {
            "request_id": row["request_id"],
            "scope": [row["agent_id"], row["neuser_id"], row["user_id"], row["chat_scope"]],
            "purpose": row["purpose"],
            "model": row["model"],
            "tokens_in": int(row["tokens_in"] or 0),
            "tokens_out": int(row["tokens_out"] or 0),
            "latency_ms": float(row["latency_ms"] or 0.0),
            "status": row["status"],
            "error_kind": row["error_kind"],
            "prompt": _decode(row["prompt_json"]),
            "reply": _decode(row["reply_json"]),
            "created_at": row["created_at"],
        }

    def listEntries(
        self,
        *,
        scope: Any,
        limit: int = 20,
        purpose: Optional[str] = None,
        model: Optional[str] = None,
        days: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        agentId, neuserId, userId, chatScope = _normalizeScope(scope)
        clauses = ["agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?"]
        params: List[Any] = [agentId, neuserId, userId, chatScope]
        if purpose:
            clauses.append("purpose=?")
            params.append(str(purpose))
        if model:
            clauses.append("model=?")
            params.append(str(model))
        if days is not None and float(days) > 0:
            clauses.append("created_at >= ?")
            params.append(time.time() - float(days) * 86400.0)
        params.append(max(1, min(int(limit), 200)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM llm_request_ledger WHERE " + " AND ".join(clauses)
                + " ORDER BY created_at DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        return [self._rowToDict(r) for r in rows]

    def aggregate(
        self,
        *,
        scope: Any,
        group_by: str = GROUP_BY_MODEL,
        purpose: Optional[str] = None,
        model: Optional[str] = None,
        days: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """按 model/purpose/day 聚合当前作用域账本读数（含 calls/tokens/耗时/失败数）。"""
        group = str(group_by or GROUP_BY_MODEL)
        if group not in GROUP_BY_VALUES:
            raise ValueError(f"非法 group_by: {group}（有效值: {GROUP_BY_VALUES}）")
        agentId, neuserId, userId, chatScope = _normalizeScope(scope)
        clauses = ["agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?"]
        params: List[Any] = [agentId, neuserId, userId, chatScope]
        if purpose:
            clauses.append("purpose=?")
            params.append(str(purpose))
        if model:
            clauses.append("model=?")
            params.append(str(model))
        if days is not None and float(days) > 0:
            clauses.append("created_at >= ?")
            params.append(time.time() - float(days) * 86400.0)
        if group == GROUP_BY_MODEL:
            keyExpr = "model"
        elif group == GROUP_BY_PURPOSE:
            keyExpr = "purpose"
        else:
            keyExpr = "substr(datetime(created_at, 'unixepoch'), 1, 10)"
        sql = (
            f"SELECT {keyExpr} AS bucket_key, COUNT(*) AS calls,"
            " SUM(tokens_in) AS tokens_in, SUM(tokens_out) AS tokens_out,"
            " AVG(latency_ms) AS avg_latency_ms,"
            " SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed_calls,"
            " SUM(CASE WHEN status='skipped' THEN 1 ELSE 0 END) AS skipped_calls"
            " FROM llm_request_ledger WHERE " + " AND ".join(clauses)
            + " GROUP BY bucket_key ORDER BY calls DESC, bucket_key ASC"
        )
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [
            {
                "key": r["bucket_key"],
                "calls": int(r["calls"] or 0),
                "tokens_in": int(r["tokens_in"] or 0),
                "tokens_out": int(r["tokens_out"] or 0),
                "avg_latency_ms": round(float(r["avg_latency_ms"] or 0.0), 2),
                "failed_calls": int(r["failed_calls"] or 0),
                "skipped_calls": int(r["skipped_calls"] or 0),
            }
            for r in rows
        ]


_store: Optional[LlmRequestLedgerStore] = None
_store_lock = threading.RLock()


def getLlmRequestLedgerStore(db_path: Optional[str] = None) -> LlmRequestLedgerStore:
    """进程级账本存储单例（DCL）。"""
    global _store
    instance = _store
    if instance is not None and db_path is None:
        return instance
    with _store_lock:
        if db_path is not None:
            return LlmRequestLedgerStore(db_path=db_path)
        if _store is None:
            _store = LlmRequestLedgerStore()
        return _store


def resetLlmRequestLedgerStore() -> None:
    global _store
    with _store_lock:
        if _store is not None:
            try:
                _store.close()
            except Exception:  # noqa: BLE001
                pass
        _store = None


def setLlmRequestLedgerStoreForTest(store: Optional[LlmRequestLedgerStore]) -> None:
    """测试夹具替换进程单例（传 None 复原）。"""
    global _store
    with _store_lock:
        _store = store


def recordLlmRequest(
    *,
    purpose: str,
    model: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    latency_ms: float = 0.0,
    status: str = STATUS_OK,
    error_kind: str = "",
    prompt: Optional[str] = None,
    reply: Optional[str] = None,
    scope: Any = None,
    agent_id: Optional[str] = None,
    neuser_id: Optional[str] = None,
    user_id: Optional[str] = None,
    chat_scope: Optional[str] = None,
    db_path: Optional[str] = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """单源 LLM 调用埋点 helper：开关关闭或任何异常均 fail-soft 返回 None。

    默认 metadata-only；仅 ``NEUROVA_LLM_LEDGER_FULL`` opt-in 时脱敏落 prompt/reply。
    """
    if not llmLedgerEnabled():
        return None
    try:
        if scope is not None:
            targetScope = _normalizeScope(scope)
        else:
            resolvedChat = str(chat_scope or "")
            if not resolvedChat:
                try:
                    from neurova.core.turn_context import get_turn_chat_scope

                    resolvedChat = str(get_turn_chat_scope() or "direct")
                except Exception:  # noqa: BLE001
                    resolvedChat = "direct"
            targetScope = _normalizeScope((
                agent_id or "default",
                neuser_id or user_id or "default",
                user_id or neuser_id or "default",
                resolvedChat,
            ))
        store = getLlmRequestLedgerStore(db_path=db_path)
        return store.record(
            scope=targetScope,
            purpose=purpose,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
            status=status,
            error_kind=error_kind,
            prompt=prompt,
            reply=reply,
            now=now,
        )
    except Exception as exc:  # noqa: BLE001 - 记账失败绝不阻断主流程
        logger.warning("LLM 账本记录失败（fail-soft，不影响主流程）: %s", exc)
        return None
