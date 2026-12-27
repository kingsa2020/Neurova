# -*- coding: utf-8 -*-
"""工具调用账本（对照报告 B4-2 / 实施计划项 2：**先记账再执行、unknown 不重放**）。

解决什么问题：外部写类工具（发邮件/发消息/写版本库/写文件等）在超时、连接断、
5xx 这类**结果不可判定**场景下，调用方（模型）往往会原样重试——第二次执行就是
第二次真实副作用。Linger 的纪律是：动作身份先落账，结果未知时**保留账目、
封锁重放**，同 key 重试返回原结果或结构化拦截，而不是再次执行。

三层结构：
- ``ToolCallJournal``：SQLite 存储层（begin 幂等 / settle 终态 / get_by_key），
  库文件在数据根（``NEUROVA_TOOL_JOURNAL_DB`` 可覆盖），模式对齐
  ``agent_run_store``（RLock + WAL + 迁移链）；
- ``run()`` 编排层：begin → 命中 running/succeeded/failed/unknown 的分流 →
  执行 → settle；unknown 与 replayed 语义在这里实现；
- ``computeKey``：幂等键 = sha256(工具名 + 规范化参数 + 作用域 + 请求级 call ID)，
  作用域 = ``<request_user_id>:<session_id>``；同一 call ID 的重试在会话内幂等，
  不同 call ID 的同参调用是独立动作，不互相误伤。

消费方：``ToolExecutor.execute``（tool_executor.py 单管道）——只读能力声明的
工具不记账（零开销），其余工具全部先记账。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "ToolCallJournal",
    "JournalEntry",
    "computeKey",
    "classifyFailure",
    "get_tool_call_journal",
    "reset_tool_call_journal",
]

#: 结果留档上限（超出截断；回放面只需要判定与主要载荷）
_RESULT_JSON_MAX = 64 * 1024
#: §3.3-8：结果留档脱敏字段（键入/命令/stdout 内容不进持久库；只留长度占位）
_TEXT_RESULT_FIELDS = {
    "computer_type": ("text",),
    "computer_paste": ("text",),
    "computer_set_value": ("value",),
    "computer_click_text": ("text",),
    "computer_shell": ("stdout", "stderr", "command"),
    "computer_ssh_exec": ("stdout", "stderr", "command"),
    "device_clipboard_write": ("text",),
    "device_clipboard_read": ("text",),
}


def sanitizeResultForJournal(tool_name: str, result: Any) -> Any:
    """结果落库前脱敏：敏感键/内联凭据打码 + 文本/命令/输出内容长度占位。"""
    if not isinstance(result, dict):
        return result
    try:
        from neurova.security.emit_masking import maskSensitiveParams

        sanitized = maskSensitiveParams(result)
    except Exception:  # noqa: BLE001 - 脱敏面故障按原样（不阻断账本）
        sanitized = dict(result)
    fields = _TEXT_RESULT_FIELDS.get(str(tool_name or ""))
    if fields:
        for key in fields:
            value = sanitized.get(key)
            if isinstance(value, str) and value:
                sanitized[key] = f"[REDACTED:{len(value)}]"
        sanitized["result_redacted"] = True
    return sanitized
#: running 条目超过该时长仍无终态 → 视为前次执行结果未知（进程崩溃/丢电）
_STALE_RUNNING_SECONDS = 600.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_call_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idem_key TEXT NOT NULL UNIQUE,
    tool_name TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    agent_id TEXT NOT NULL DEFAULT '',
    tenant_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    result_json TEXT,
    error_class TEXT,
    replay_count INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0,
    settled_at REAL
);
CREATE INDEX IF NOT EXISTS idx_tool_call_journal_key
    ON tool_call_journal(idem_key);
"""

# 迁移链（对齐 agent_run_store 的版本化惯例；v1 即全量 schema）
_MIGRATIONS = [_SCHEMA]


@dataclass(frozen=True)
class JournalEntry:
    """一条工具调用账目（不可变快照；status 含 cancelled 终态）。"""

    id: int
    idem_key: str
    tool_name: str
    scope: str
    owner: str
    status: str
    result_json: Optional[str]
    error_class: Optional[str]
    replay_count: int = 0
    created_at: float = 0.0
    settled_at: Optional[float] = None
    agent_id: str = ""
    tenant_id: str = ""


def computeKey(tool_name: str, params: Dict[str, Any], scope: str, callId: str) -> str:
    """请求级幂等键：工具名 + 规范化参数 + 作用域 + call ID。

    参数规范化：JSON 序列化按键排序（键序无关）；不可序列化值退化为 str()。
    作用域 = ``<request_user_id>:<session_id>``；call ID 区分真实动作与网络重试。
    """
    callId = str(callId or "")
    if not callId:
        raise ValueError("工具账本幂等键必须提供请求级 call ID")
    try:
        canonical = json.dumps(params or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - 不可序列化参数退化为字符串化
        canonical = str(params)
    raw = f"{tool_name}\n{canonical}\n{scope}\n{callId}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def classifyFailure(result: Optional[Dict[str, Any]] = None, exc: Optional[BaseException] = None) -> str:
    """失败分类：结果不可判定（超时/断连/限流/5xx 类）→ ``unknown``，否则 ``failed``。

    unknown 的后果由调用方（run 编排）执行：同 key 重试被封锁，不再产生第二次
    真实副作用。关键词保守列举——拿不准的一律按 failed（可回放、不封锁）。
    """
    text = ""
    if exc is not None:
        text = str(exc)
    elif isinstance(result, dict):
        text = str(result.get("error") or "")
    lowered = text.lower()
    markers = (
        "timeout", "timed out", "connection", "network", "unreachable",
        "rate limit", "overloaded", "temporarily unavailable", "reset by peer",
        "502", "503", "504",
    )
    if any(marker in lowered for marker in markers):
        return "unknown"
    return "failed"


class ToolCallJournal:
    """工具调用账本（每实例一个 SQLite 连接，RLock 串行写，WAL）。"""

    def __init__(self, db_path: Any = None, enabled: Optional[bool] = None):
        from neurova.core.data_root import get_data_root

        self.db_path = str(
            db_path
            or os.environ.get("NEUROVA_TOOL_JOURNAL_DB")
            or (get_data_root() / "tool_call_journal.db")
        )
        self.enabled = (
            enabled if enabled is not None else os.environ.get("NEUROVA_TOOL_JOURNAL", "1") != "0"
        )
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        with self._lock, self._conn:
            for step in _MIGRATIONS:
                self._conn.executescript(step)
            columns = {row[1] for row in self._conn.execute(
                "PRAGMA table_info(tool_call_journal)"
            )}
            for column in ("owner", "agent_id", "tenant_id"):
                if column not in columns:
                    self._conn.execute(
                        "ALTER TABLE tool_call_journal ADD COLUMN %s TEXT NOT NULL DEFAULT ''"
                        % column
                    )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── 存储层 ──────────────────────────────────────────────────────

    def begin(
        self, idem_key: str, tool_name: str, scope: str = "", owner: str = "",
        agentId: str = "", tenantId: str = "",
    ) -> Tuple[JournalEntry, bool]:
        """原子创建并认领；返回 (条目, 是否本次创建)。已有 running 只有 owner 能继续。"""
        owner = str(owner or "")
        if not owner:
            raise ValueError("工具账本认领必须提供请求级 call ID")
        now = time.time()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO tool_call_journal"
                " (idem_key, tool_name, scope, owner, agent_id, tenant_id,"
                "  status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'running', ?)",
                (idem_key, tool_name, scope, owner,
                 str(agentId or ""), str(tenantId or ""), now),
            )
            claimed = cursor.rowcount == 1
            row = self._conn.execute(
                "SELECT * FROM tool_call_journal WHERE idem_key = ?", (idem_key,)
            ).fetchone()
        return self._toEntry(row), claimed

    def settle(
        self,
        entry_id: int,
        status: str,
        result_json: Optional[str] = None,
        error_class: Optional[str] = None,
        owner: str = "",
    ) -> bool:
        """仅 running 属主可原子收敛；取消写 cancelled，过期失联写 unknown。"""
        if status == "running":
            raise ValueError("running 不是终态，不能 settle")
        if status not in ("succeeded", "failed", "unknown", "cancelled"):
            raise ValueError(f"不支持的工具账本终态: {status}")
        owner = str(owner or "")
        if not owner:
            raise ValueError("工具账本收敛必须提供 owner")
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "UPDATE tool_call_journal SET status = ?, result_json = ?,"
                " error_class = ?, settled_at = ? WHERE id = ? AND status = 'running' AND owner = ?",
                (status, result_json, error_class, time.time(), entry_id, owner),
            )
            return cursor.rowcount == 1

    def get_by_key(self, idem_key: str) -> Optional[JournalEntry]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tool_call_journal WHERE idem_key = ?", (idem_key,)
            ).fetchone()
        return self._toEntry(row) if row is not None else None

    def get_by_id(self, entry_id: int, scope: str = "") -> Optional[JournalEntry]:
        """按账目主键查询（scope 非空时同时校验作用域，跨作用域返回 None）。"""
        if not self.enabled:
            return None
        query = "SELECT * FROM tool_call_journal WHERE id = ?"
        args: list = [int(entry_id)]
        if scope:
            query += " AND scope = ?"
            args.append(str(scope))
        with self._lock:
            row = self._conn.execute(query, tuple(args)).fetchone()
        return self._toEntry(row) if row is not None else None

    def get_by_owner(self, scope: str, owner: str) -> Optional[JournalEntry]:
        """按作用域 + 请求级 call ID 查最近一条账目（动作收据查询面用）。"""
        if not self.enabled:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tool_call_journal WHERE scope = ? AND owner = ?"
                " ORDER BY id DESC LIMIT 1",
                (str(scope), str(owner)),
            ).fetchone()
        return self._toEntry(row) if row is not None else None

    def recentEntries(
        self, tool_name: str = "", limit: int = 200, scopePrefix: str = "",
        agentId: str = "", tenantId: str = "",
    ) -> list:
        """只读历史：取已收敛账目（succeeded/failed/unknown），供预测基线。

        不计 running/cancelled——未判定或主动取消不是成功/失败证据。
        `scopePrefix` 非空时只取该前缀的作用域（PHL 预测不得拿别的用户/会话
        的失败率触发本回合门控）；空串保持旧全库行为。
        返回 dict 列表（含 status/error_class/settled_at/created_at），按时间倒序。
        """
        if not self.enabled:
            return []
        query = (
            "SELECT tool_name, status, error_class, settled_at, created_at"
            " FROM tool_call_journal"
            " WHERE status IN ('succeeded', 'failed', 'unknown')"
        )
        args: list = []
        if str(tool_name or "").strip():
            query += " AND tool_name = ?"
            args.append(str(tool_name).strip())
        prefix = str(scopePrefix or "")
        if prefix:
            query += " AND substr(scope, 1, ?) = ?"
            args.extend([len(prefix), prefix])
        if str(agentId or "").strip():
            query += " AND agent_id = ?"
            args.append(str(agentId).strip())
        if str(tenantId or "").strip():
            query += " AND tenant_id = ?"
            args.append(str(tenantId).strip())
        query += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit or 200), 2000)))
        with self._lock:
            rows = self._conn.execute(query, tuple(args)).fetchall()
        return [dict(row) for row in rows]

    def hasUnknown(
        self,
        tool_names: Optional[frozenset] = None,
        scope: Optional[str] = None,
    ) -> bool:
        """是否存在 unknown 终态账目（可按工具名与作用域过滤）——只读判据。

        消费方：``computer_use.lane_mutex`` 的车道互斥——同作用域内某侧上一次
        外部写结果未知时，对侧车道拒绝执行，不在未知状态上叠加副作用。
        scope 传 None 表示不限作用域；传空串只匹配未带作用域的账目。
        """
        if not self.enabled:
            return False
        query = "SELECT 1 FROM tool_call_journal WHERE status = 'unknown'"
        args: list = []
        if tool_names:
            marks = ",".join("?" for _ in tool_names)
            query += f" AND tool_name IN ({marks})"
            args.extend(tool_names)
        if scope is not None:
            query += " AND scope = ?"
            args.append(scope)
        query += " LIMIT 1"
        with self._lock:
            row = self._conn.execute(query, tuple(args)).fetchone()
        return row is not None

    def _toEntry(self, row: sqlite3.Row) -> JournalEntry:
        return JournalEntry(
            id=int(row["id"]),
            idem_key=str(row["idem_key"]),
            tool_name=str(row["tool_name"]),
            scope=str(row["scope"] or ""),
            owner=str(row["owner"] or ""),
            agent_id=str(row["agent_id"] or ""),
            tenant_id=str(row["tenant_id"] or ""),
            status=str(row["status"]),
            result_json=row["result_json"],
            error_class=row["error_class"],
            replay_count=int(row["replay_count"] or 0),
            created_at=float(row["created_at"] or 0.0),
            settled_at=row["settled_at"],
        )

    # ── 编排层 ──────────────────────────────────────────────────────

    async def run(
        self,
        idem_key: str,
        tool_name: str,
        scope: str,
        invoke: Callable[[], Any],
        is_success: Callable[[Dict[str, Any]], bool],
        owner: str = "",
        agentId: str = "",
        tenantId: str = "",
    ) -> Dict[str, Any]:
        """先记账再执行的编排入口（键由调用方经 ``computeKey`` 预计算）。

        - 新 key：begin(running) → 执行 → settle(succeeded/failed/unknown/cancelled)；
        - 命中 succeeded/failed：仅同一请求级 call ID 可回放原结果，其他调用拒绝；
        - 命中 unknown/cancelled（含超时未收敛的 stale running）：**封锁重放**，返回
          结构化拦截，不执行；
        - 账本关闭（``enabled=False``）：直接执行，零拦截。
        """
        if not self.enabled:
            return await invoke()

        owner = str(owner or "")
        if not owner:
            raise ValueError("工具账本执行必须提供请求级 call ID")
        entry, claimed = self.begin(
            idem_key, tool_name, scope, owner=owner,
            agentId=agentId, tenantId=tenantId,
        )

        if entry.status == "cancelled":
            return {
                "error": "工具调用已取消，终态不因重试恢复执行",
                "code": "tool_call_cancelled", "journal_id": entry.id,
                "tool_name": tool_name, "action_id": owner,
            }
        if entry.status == "unknown" or (
            entry.status == "running" and (time.time() - entry.created_at) > _STALE_RUNNING_SECONDS
        ):
            if entry.status == "running":
                self.settle(entry.id, "unknown", error_class="stale_running", owner=entry.owner)
            return {
                "error": (
                    "工具调用结果未知：此前一次执行未能确认结果，"
                    "为避免重复副作用已拦截本次重复执行"
                ),
                "code": "tool_result_unknown",
                "journal_id": entry.id,
                "tool_name": tool_name,
                "action_id": owner,
            }
        if entry.status == "running" and (not claimed or entry.owner != owner):
            return {
                "error": "同一业务幂等键仍在执行，当前请求级 call ID 不是认领者",
                "code": "tool_call_in_progress", "journal_id": entry.id,
                "tool_name": tool_name, "owner": entry.owner,
                "action_id": owner,
            }
        if entry.status in ("succeeded", "failed"):
            if entry.owner != owner:
                return {
                    "error": "该业务幂等键已有终态，仅原请求级 call ID 可回放",
                    "code": "tool_call_terminal_owner_mismatch",
                    "journal_id": entry.id,
                    "tool_name": tool_name,
                    "action_id": owner,
                }
            replay: Dict[str, Any]
            if entry.result_json:
                try:
                    replay = json.loads(entry.result_json)
                except Exception:  # noqa: BLE001 - 留档损坏时退化为错误回放
                    replay = {"error": entry.error_class or "journal_corrupted"}
            else:
                replay = {"error": entry.error_class or "unknown"}
            if isinstance(replay, dict):
                replay["replayed"] = True
                with self._lock, self._conn:
                    self._conn.execute(
                        "UPDATE tool_call_journal SET replay_count = replay_count + 1"
                        " WHERE id = ?",
                        (entry.id,),
                    )
            return replay

        # 新账目：执行并收敛。取消抢先落 cancelled 后，迟到结果不得覆盖终态。
        try:
            result = await invoke()
        except asyncio.CancelledError:
            self.cancel(idem_key, owner=owner, error_class="cancelled_by_caller")
            raise
        except Exception as exc:  # noqa: BLE001 - 异常也必须收敛账目
            status = classifyFailure(exc=exc)
            self.settle(entry.id, status, error_class=type(exc).__name__, owner=owner)
            raise
        status = "succeeded" if is_success(result) else classifyFailure(result=result)
        storedResult = sanitizeResultForJournal(tool_name, result)
        try:
            result_json = json.dumps(storedResult, ensure_ascii=False, default=str)[:_RESULT_JSON_MAX]
        except Exception:  # noqa: BLE001 - 不可序列化结果只留摘要
            result_json = json.dumps({"tool_name": tool_name}, ensure_ascii=False)
        if self.settle(
            entry.id,
            status,
            result_json=result_json,
            error_class=None if status == "succeeded" else str((result or {}).get("error") or "")[:200],
            owner=owner,
        ):
            return result
        current = self.get_by_key(idem_key)
        if current is not None and current.status == "cancelled":
            return {
                "error": "工具调用已被取消，迟到结果不写入终态",
                "code": "tool_call_cancelled",
                "journal_id": entry.id,
                "tool_name": tool_name,
            }
        return result

    def cancel(self, idem_key: str, owner: str, error_class: str = "cancelled_by_caller") -> bool:
        """请求取消只把仍由该 owner 持有的 running 账目原子写为 cancelled。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT id, owner FROM tool_call_journal WHERE idem_key = ?", (idem_key,)
            ).fetchone()
        if row is None or str(row["owner"] or "") != str(owner):
            return False
        return self.settle(int(row["id"]), "cancelled", error_class=error_class, owner=owner)


# ── 进程级单例（DCL + RLock，仓规） ──────────────────────────────────

_journal_instance: Optional[ToolCallJournal] = None
_journal_lock = threading.RLock()


#: 账本结构化拒绝码全集：这些结果产生于工具**真正执行之前**（记账层的
#: 归属/终态判定），不是工具执行产物——消费方（如 U11 失败分级重试门）
#: 不得把它们当工具失败记账，否则原 call ID 的合法回放会被误抑制。
JOURNAL_REJECTION_CODES = (
    "tool_call_cancelled",
    "tool_call_in_progress",
    "tool_call_terminal_owner_mismatch",
    "tool_result_unknown",
    "tool_call_id_missing",
)


def isJournalRejection(result: Any) -> bool:
    """判定一个结果是否为账本结构化拒绝（而非工具执行结果）。"""
    return isinstance(result, dict) and str(result.get("code") or "") in JOURNAL_REJECTION_CODES


def get_tool_call_journal() -> ToolCallJournal:
    global _journal_instance
    if _journal_instance is not None:
        return _journal_instance
    with _journal_lock:
        if _journal_instance is None:
            _journal_instance = ToolCallJournal()
        return _journal_instance


def reset_tool_call_journal() -> None:
    """重置单例（测试专用；换库文件的测试先改 env 再 reset）。"""
    global _journal_instance
    with _journal_lock:
        _journal_instance = None


# ── execute() 编排（从 tool_executor.execute 搬入，尺寸棘轮：执行器文件只减不增）──


async def executeWithJournal(executor: Any, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """ToolExecutor.execute 的完整编排（控制工具分支 + 记账 + 单工具管道委托）。

    executor 按鸭子类型取 ``_execute_single_tool`` / ``_result_is_success`` /
    ``_agent``——存在经 ``object.__new__`` 跳过 ``__init__`` 的构造路径
    （如 A6 测试），一律 ``getattr`` 兜底，不假设属性必然存在。
    """
    from neurova.builtin_tools import stripTaskNameParams
    from neurova.context import tool_search as _ts

    # 执行咽喉统一剥 taskName* 展示元数据：文本工具调用（text_call_tools）、
    # 外部 API 等不经过 loops/base.py 顶层剥离的入口也必须干净；严格参数白名单
    # 的工具（computer_*/browser_*）收到这两个键会报「未知参数」。
    if isinstance(params, dict):
        params = stripTaskNameParams(params)

    if tool_name in ("tool_search", "tool_describe", "tool_call"):
        if tool_name == "tool_call":
            real_name = str((params or {}).get("name", ""))
            arguments = (params or {}).get("arguments") or {}
            if not real_name:
                return {"error": "tool_call 缺少 name 参数"}
            if real_name in _ts.CONTROL_TOOL_NAMES:
                return {"error": "tool_call 不能调用控制工具自身"}
            catalog_names = {e["name"] for e in _ts.get_active_catalog()}
            if real_name not in catalog_names:
                return {"error": f"工具 {real_name} 不在隐藏目录中（可能为直连工具，直接调用即可）"}
            # 嵌套 arguments 同样要剥 taskName* 展示元数据：外层处理只剥顶层参数，
            # 内层放行会让严格参数白名单的工具（如 browser_tab_open）报未知参数。
            return await _runJournaledCall(
                executor, real_name, stripTaskNameParams(arguments)
            )
        return _ts.handle_control_tool(tool_name, params)

    return await _runJournaledCall(executor, tool_name, params)


async def _runJournaledCall(executor: Any, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    from neurova.agent import prediction_ledger

    predictionId = prediction_ledger.beginToolPrediction(
        tool_name, params, executor=executor
    )
    started = time.monotonic()
    try:
        result = await _runJournaledCallCore(executor, tool_name, params)
    except BaseException as exc:
        prediction_ledger.finishToolPrediction(
            predictionId, None, success=False, error=str(exc),
            toolName=tool_name,
            elapsedMs=(time.monotonic() - started) * 1000.0,
        )
        raise
    prediction_ledger.finishToolPrediction(
        predictionId, result, skipped=isJournalRejection(result),
        toolName=tool_name,
        elapsedMs=(time.monotonic() - started) * 1000.0,
    )
    return result


async def _runJournaledCallCore(executor: Any, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    journal = get_tool_call_journal()
    if not journal.enabled or not _shouldJournal(executor, tool_name):
        return await executor._execute_single_tool(tool_name, params)
    scope = _journalScope(executor)
    from neurova.core.turn_context import get_turn_tool_call_id, set_turn_tool_call_id

    callId = str(get_turn_tool_call_id() or "").strip()
    generatedCallId = False
    if not callId:
        # A05-01 根修：REST/肌肉记忆/本体动作/CUA 评测等非原生工具轮入口没有
        # 请求级 call ID；账本拒绝会把所有写工具 100% 挡死。此处生成"本次调用级"
        # 唯一 ID（任务级 ContextVar，执行期给治理/审批/重试闸同一身份），
        # 执行完立即清理——下一次同参调用生成新 key，不复用旧结果。
        callId = f"auto_{uuid.uuid4().hex}"
        set_turn_tool_call_id(callId)
        generatedCallId = True
    try:
        key = computeKey(tool_name, params, scope, callId)
        agent = getattr(executor, "_agent", None)
        from neurova.agent.agent_identity import resolveAgentId

        agentId = resolveAgentId(agent)
        try:
            from neurova.auth.user_group_model import currentUserTenantId

            tenantId = str(currentUserTenantId() or "")
        except Exception:  # noqa: BLE001 - 租户面故障按空作用域（旧行为）
            tenantId = ""
        result = await journal.run(
            key,
            tool_name,
            scope,
            invoke=lambda: executor._execute_single_tool(tool_name, params),
            is_success=getattr(executor, "_result_is_success", None) or (lambda result: True),
            owner=callId,
            agentId=agentId,
            tenantId=tenantId,
        )
        # 未知结果进统一收据（J1）：只给路线可判定的 computer_* 工具补 action_result；
        # 非计算机工具/路线不可判定工具保持原结构（不伪造 route）。
        if isinstance(result, dict) and tool_name.startswith("computer_"):
            try:
                from neurova.computer_use.action_result import attachOutcomeUnknown

                result = attachOutcomeUnknown(tool_name, result, callId)
            except Exception:  # noqa: BLE001 - 收据补全失败不改变账本拦截事实
                logger.debug("未知收据补全失败（忽略）: %s", tool_name, exc_info=True)
        return result
    finally:
        if generatedCallId:
            set_turn_tool_call_id(None)


def _shouldJournal(executor: Any, tool_name: str) -> bool:
    """只读能力声明的工具不记账（零开销）；未声明/未知工具按非只读记账。

    能力解析走 `tool_coordinator.resolveToolCapability` 单一入口（内置 + MCP）。
    """
    try:
        from neurova.agent.tool_coordinator import resolveToolCapability

        capability = resolveToolCapability(tool_name)
    except Exception:  # noqa: BLE001 - 能力面故障按保守侧（记账）处置
        return True
    if capability is not None and capability.readOnly:
        return False
    return True


def _journalScope(executor: Any) -> str:
    """账本作用域：<request_user_id>:<session_id>（键在会话内判重，跨会话不误伤）。"""
    agent = getattr(executor, "_agent", None)
    session_id = getattr(agent, "current_session_id", None) or ""
    try:
        from neurova.core.identity_context import get_request_user_id

        user_id = get_request_user_id() or "anonymous"
    except Exception:  # noqa: BLE001 - 身份面故障退化为匿名（账本仍按会话判重）
        user_id = "anonymous"
    return f"{user_id}:{session_id}"
