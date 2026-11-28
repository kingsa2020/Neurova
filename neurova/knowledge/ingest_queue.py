# -*- coding: utf-8 -*-
"""知识摄取持久队列。

channel_ingress_queue 同型、按知识面裁剪：
  - SQLite（版本域 knowledge_ingress）+ dedupe_key UNIQUE 幂等 + FIFO claim
    + 租约（过期可接管）+ max_attempts 死信 + 启动 reconcile（processing→
    pending 崩溃重跑）；
  - 上传字节落 `data/knowledge_ingress/files/<task_id>__<safe-name>`，任务行
    只存路径引用（不把 BLOB 塞 payload）；done 后文件删除，dead 保留供排查；
  - drain 循环由 app 启动装配（in-process asyncio + to_thread），失败 nack。

与同步路径的行为差异（如实）：异步任务不做图谱抽取（`_try_extract_to_graph`
依赖 Request/app state），result.graph="skipped_async"——需要图谱联动走
sync=true。SSRF 等安全校验保持在端点层（入队前），不因异步而后置。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from neurova.core.atomic_io import atomic_write_bytes
from neurova.core.database import short_connection, short_transaction
from neurova.core.db_migration import migrate as apply_migrations, register_migration
from neurova.core.logger import get_logger
from neurova.core.data_root import get_data_root

logger = get_logger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_ingress_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL UNIQUE,
    dedupe_key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    filename TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    storage_path TEXT NOT NULL DEFAULT '',
    agent_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    attempt INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    result_ids TEXT NOT NULL DEFAULT '[]',
    claimed_by TEXT,
    claimed_at REAL,
    claim_token TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_knowledge_ingress_status ON knowledge_ingress_events(status, id);
"""
register_migration(1, _SCHEMA, domain="knowledge_ingress")

# P1#12：阶段 span 表——
# 每个 (task, stage) 一行，worker 在各阶段边界记录 running/done/failed，
# UI 渲染解析时间线；cancel 把未完结阶段标 cancelled。单进程秒级任务，
_SPAN_SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_ingress_spans (
    task_id    TEXT NOT NULL,
    stage      TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',
    error      TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (task_id, stage)
);
"""
register_migration(2, _SPAN_SCHEMA, domain="knowledge_ingress")

# 阶段顺序（UI 时间线渲染序）：claim 后 parse → 抽取 extract → 入库 index
SPAN_STAGES = ("parse", "extract", "index")


def _add_tenant_column(conn: sqlite3.Connection) -> None:
    """v3（KNOW-08）：事件行补租户列——dedupe 与异步落库都按租户分区。

    存量行归 default（旧行为 everything-in-default 的如实延续）。"""
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(knowledge_ingress_events)")}
    if "tenant_id" not in columns:
        conn.execute(
            "ALTER TABLE knowledge_ingress_events"
            " ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default'")


register_migration(3, _add_tenant_column, domain="knowledge_ingress")


def _add_claim_token_column(conn: sqlite3.Connection) -> None:
    """v4：每次 claim 的 fencing token，过期接管后拒绝旧 worker 的终态写入。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(knowledge_ingress_events)")}
    if "claim_token" not in columns:
        conn.execute("ALTER TABLE knowledge_ingress_events ADD COLUMN claim_token TEXT NOT NULL DEFAULT ''")


register_migration(4, _add_claim_token_column, domain="knowledge_ingress")

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _observationWhere(user_id: Optional[str], tenant_id: Optional[str],
                      alias: str = "") -> tuple[str, List[Any]]:
    """None 表示内部无域读取；空串是真实边界，不能用真假值跳过过滤。"""
    clauses: List[str] = []
    params: List[Any] = []
    prefix = f"{alias}." if alias else ""
    if user_id is not None:
        clauses.append(f"{prefix}user_id=?")
        params.append(str(user_id))
    if tenant_id is not None:
        clauses.append(f"{prefix}tenant_id=?")
        params.append(str(tenant_id))
    return " AND ".join(clauses), params


def task_status(row: Optional[Dict[str, Any]]) -> str:
    return (row or {}).get("status") or "unknown"


class KnowledgeIngressQueue:
    """知识摄取任务队列（短连接事务；文件 intent 与任务行补偿收敛）。"""

    def __init__(
        self,
        db_path=None,
        files_dir=None,
        max_attempts: int = 3,
        lease_seconds: float = 120.0,
    ):
        base = get_data_root() / "knowledge_ingress"
        self.db_path = str(db_path or base / "ingress.db")
        self.files_dir = Path(files_dir or base / "files")
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.max_attempts = max_attempts
        self.lease_seconds = lease_seconds
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with short_transaction(self.db_path) as conn:
            apply_migrations(conn, "knowledge_ingress")

    def close(self) -> None:
        """归还并关闭本库空闲短连接；后续操作可按需重新借连。"""
        if not self.db_path.startswith(":memory:"):
            from neurova.core.connection_pool import get_connection_pool

            get_connection_pool(self.db_path).close_all()

    # ── 生产侧 ──────────────────────────────────────────────────

    def enqueue_upload(self, filename: str, data: bytes, agent_id: str, user_id: str,
                       tenant_id: str = "default") -> Dict[str, Any]:
        digest = hashlib.sha256(data).hexdigest()
        # KNOW-08：dedupe 按租户分区——同用户跨租户同内容不互相吞
        dedupe = f"up:{digest}:{tenant_id or 'default'}:{agent_id}:{user_id}"
        task_id = f"kin_{digest[:12]}_{os.urandom(4).hex()}"
        safe = _SAFE_NAME.sub("_", filename or "imported")[:80]
        storage = self.files_dir / f"{task_id}__{safe}"
        return self._insert(
            task_id=task_id, dedupe=dedupe, source="upload", filename=filename or "",
            url="", storage_path=str(storage), agent_id=agent_id, user_id=user_id,
            tenant_id=tenant_id, on_conflict_storage=storage, upload_data=data,
        )

    def enqueue_url(self, url: str, title_hint: str, agent_id: str, user_id: str,
                    tenant_id: str = "default") -> Dict[str, Any]:
        digest = hashlib.sha256(url.encode()).hexdigest()
        dedupe = f"url:{digest}:{tenant_id or 'default'}:{agent_id}:{user_id}"
        task_id = f"kin_{digest[:12]}_{os.urandom(4).hex()}"
        return self._insert(
            task_id=task_id, dedupe=dedupe, source="url", filename=title_hint or "",
            url=url, storage_path="", agent_id=agent_id, user_id=user_id,
            tenant_id=tenant_id, on_conflict_storage=None, upload_data=None,
        )

    def _insert(self, *, task_id, dedupe, source, filename, url, storage_path,
                agent_id, user_id, tenant_id, on_conflict_storage, upload_data) -> Dict[str, Any]:
        tenant = str(tenant_id or "default")
        status = "staging" if upload_data is not None else "pending"
        duplicate = None
        with short_transaction(self.db_path) as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO knowledge_ingress_events (task_id, dedupe_key, source,"
                " filename, url, storage_path, agent_id, user_id, tenant_id, status,"
                " created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?, ?, ?, ?)",
                (task_id, dedupe, source, filename, url, storage_path, agent_id, user_id,
                 tenant, status, _now_iso(), _now_iso()),
            )
            if cur.rowcount == 0:
                # 重复内容：删本次临时文件，复用既有任务（幂等语义）
                if on_conflict_storage and on_conflict_storage.exists():
                    try:
                        on_conflict_storage.unlink()
                    except OSError as exc:
                        logger.warning("摄取重复上传临时文件清理失败: %s (%s)", on_conflict_storage, exc)
                row = conn.execute(
                    "SELECT * FROM knowledge_ingress_events WHERE dedupe_key=?", (dedupe,)
                ).fetchone()
                duplicate = dict(row)
        if duplicate is not None:
            if duplicate["status"] == "staging" and upload_data is not None:
                # 首个调用若崩溃，已返回的幂等任务不能随 startup 对账消失；
                # 重复上传用同一 dedupe 行完成 intent，而不是新造第二条任务。
                existingPath = duplicate["storage_path"]
                atomic_write_bytes(existingPath, upload_data)
                with short_transaction(self.db_path) as conn:
                    conn.execute(
                        "UPDATE knowledge_ingress_events SET status='pending', updated_at=?"
                        " WHERE task_id=? AND status='staging'",
                        (_now_iso(), duplicate["task_id"]),
                    )
                latest = self.get(duplicate["task_id"])
                if latest is None:
                    raise RuntimeError(f"摄取任务 intent 已消失: {duplicate['task_id']}")
                duplicate = latest
            duplicate["replayed"] = True
            return duplicate
        if upload_data is not None:
            try:
                atomic_write_bytes(storage_path, upload_data)
                with short_transaction(self.db_path) as conn:
                    cur = conn.execute(
                        "UPDATE knowledge_ingress_events SET status='pending', updated_at=?"
                        " WHERE task_id=? AND status='staging'",
                        (_now_iso(), task_id),
                    )
                    if cur.rowcount != 1:
                        raise RuntimeError(f"摄取任务 intent 丢失: {task_id}")
            except BaseException:
                try:
                    Path(storage_path).unlink(missing_ok=True)
                    with short_transaction(self.db_path) as conn:
                        conn.execute(
                            "DELETE FROM knowledge_ingress_events"
                            " WHERE task_id=? AND status='staging'",
                            (task_id,),
                        )
                except Exception as exc:  # noqa: BLE001 - 补偿失败不掩盖原始故障
                    logger.error("摄取任务补偿失败 task=%s: %s", task_id, exc)
                raise
        return self.get(task_id) or {"task_id": task_id, "status": "pending"}

    # ── 消费侧 ──────────────────────────────────────────────────

    def claim(self, worker: str = "drain") -> Optional[Dict[str, Any]]:
        """BEGIN IMMEDIATE 串行化跨实例选取与租约写入，返回 claim 后的真实行。"""
        with short_transaction(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = conn.execute(
                "SELECT * FROM knowledge_ingress_events WHERE status='pending'"
                " OR (status='processing' AND (claimed_at IS NULL OR claimed_at < ?))"
                " ORDER BY id LIMIT 1",
                (now - self.lease_seconds,),
            ).fetchone()
            if not row:
                return None
            claimed = conn.execute(
                "UPDATE knowledge_ingress_events SET status='processing', claimed_by=?,"
                " claimed_at=?, claim_token=?, attempt=attempt+1, updated_at=? WHERE task_id=?"
                " RETURNING *",
                (worker, now, uuid.uuid4().hex, _now_iso(), row["task_id"]),
            ).fetchone()
            return dict(claimed)

    def ack(self, task_id: str, item_ids: Optional[List[str]] = None, *,
            claim_token: Optional[str] = None) -> bool:
        # P1#12：cancelled 守卫——在飞 worker 完成后不得把取消的任务复活为 done
        with short_transaction(self.db_path) as conn:
            cur = conn.execute(
                "UPDATE knowledge_ingress_events SET status='done', error=NULL, result_ids=?,"
                " claimed_by=NULL, claimed_at=NULL, updated_at=?"
                " WHERE task_id=? AND status='processing' AND status != 'cancelled'"
                " AND claim_token=?",
                (json.dumps(item_ids or []), _now_iso(), task_id, claim_token or ""),
            )
        if cur.rowcount == 1:
            self._cleanup_file(task_id)
        return cur.rowcount == 1

    def nack(self, task_id: str, error: str, *, claim_token: Optional[str] = None) -> bool:
        with short_transaction(self.db_path) as conn:
            cur = conn.execute(
                "UPDATE knowledge_ingress_events SET"
                " status=CASE WHEN attempt >= ? THEN 'dead' ELSE 'pending' END,"
                " error=?, claimed_by=NULL, claimed_at=NULL, updated_at=?"
                " WHERE task_id=? AND status='processing' AND status != 'cancelled'"
                " AND claim_token=?",
                (self.max_attempts, error[:500], _now_iso(), task_id, claim_token or ""),
            )
        return cur.rowcount == 1

    def dead(self, task_id: str, error: str, *, claim_token: Optional[str] = None) -> bool:
        """确定性失败直入死信（不耗尽 attempts——如抽取失败/暂存文件缺失，
        重试无意义）。文件保留供排查。"""
        with short_transaction(self.db_path) as conn:
            cur = conn.execute(
                "UPDATE knowledge_ingress_events SET status='dead', error=?,"
                " claimed_by=NULL, claimed_at=NULL, updated_at=?"
                " WHERE task_id=? AND status='processing' AND status != 'cancelled'"
                " AND claim_token=?",
                (error[:500], _now_iso(), task_id, claim_token or ""),
            )
        return cur.rowcount == 1

    def _cleanup_file(self, task_id: str) -> None:
        row = self.get(task_id)
        path = (row or {}).get("storage_path")
        if path:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("摄取任务文件清理失败 task=%s: %s", task_id, exc)

    # ── 对账/观测 ───────────────────────────────────────────────

    def reconcile_at_startup(self) -> List[str]:
        """收敛崩溃 intent：processing→pending；staging 删行；done 残留文件补删。"""
        with short_connection(self.db_path) as conn:
            staging = conn.execute(
                "SELECT task_id, storage_path FROM knowledge_ingress_events WHERE status='staging'"
            ).fetchall()
            doneFiles = conn.execute(
                "SELECT storage_path FROM knowledge_ingress_events"
                " WHERE status='done' AND storage_path != ''"
            ).fetchall()
            referenced = {
                str(row["storage_path"]) for row in conn.execute(
                    "SELECT storage_path FROM knowledge_ingress_events WHERE storage_path != ''"
                ).fetchall()
            }
        removedStaging = []
        for row in staging:
            path = Path(row["storage_path"])
            try:
                path.unlink(missing_ok=True)
                removedStaging.append(row["task_id"])
            except OSError as exc:
                logger.error("摄取 staging 文件清理失败 task=%s: %s", row["task_id"], exc)
        for row in doneFiles:
            try:
                Path(row["storage_path"]).unlink(missing_ok=True)
            except OSError as exc:
                logger.error("摄取 done 残留文件清理失败: %s (%s)", row["storage_path"], exc)
        for orphan in self.files_dir.iterdir():
            if orphan.is_file() and str(orphan) not in referenced:
                try:
                    orphan.unlink()
                    logger.info("摄取启动清理无任务行文件: %s", orphan)
                except OSError as exc:
                    logger.error("摄取孤儿文件清理失败: %s (%s)", orphan, exc)
        with short_transaction(self.db_path) as conn:
            expiredBefore = time.time() - self.lease_seconds
            rows = conn.execute(
                "SELECT task_id FROM knowledge_ingress_events WHERE status='processing'"
                " AND (claimed_at IS NULL OR claimed_at < ?)",
                (expiredBefore,),
            ).fetchall()
            if rows:
                conn.execute(
                    "UPDATE knowledge_ingress_events SET status='pending', claimed_by=NULL,"
                    " claimed_at=NULL, updated_at=?"
                    " WHERE status='processing' AND (claimed_at IS NULL OR claimed_at < ?)",
                    (_now_iso(), expiredBefore),
                )
            if removedStaging:
                conn.executemany(
                    "DELETE FROM knowledge_ingress_events WHERE task_id=? AND status='staging'",
                    [(taskId,) for taskId in removedStaging],
                )
        ids = [r["task_id"] for r in rows]
        if ids:
            logger.info("知识摄取队列启动收敛: %d 个 processing→pending", len(ids))
        return ids

    def get(self, task_id: str, *, user_id: Optional[str] = None,
            tenant_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        where, params = _observationWhere(user_id, tenant_id)
        scoped = " AND " + where if where else ""
        with short_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_ingress_events WHERE task_id=?" + scoped,
                [task_id, *params],
            ).fetchone()
        return dict(row) if row else None

    def list_recent(self, limit: int = 50, *, user_id: Optional[str] = None,
                    tenant_id: Optional[str] = None) -> List[Dict[str, Any]]:
        where, params = _observationWhere(user_id, tenant_id)
        scoped = " WHERE " + where if where else ""
        with short_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM knowledge_ingress_events" + scoped
                + " ORDER BY id DESC LIMIT ?", [*params, limit],
            ).fetchall()
        return [dict(r) for r in rows]

    def stats(self, *, user_id: Optional[str] = None,
              tenant_id: Optional[str] = None) -> Dict[str, int]:
        where, params = _observationWhere(user_id, tenant_id)
        scoped = " WHERE " + where if where else ""
        with short_connection(self.db_path) as conn:
            counts = {s: 0 for s in ("pending", "processing", "done", "dead", "cancelled")}
            for status, n in conn.execute(
                "SELECT status, COUNT(*) FROM knowledge_ingress_events" + scoped
                + " GROUP BY status", params,
            ).fetchall():
                if status in counts:
                    counts[status] = int(n)
        return counts

    # ── P1#12 阶段 span 时间线 + stop-parse──

    def record_span(self, task_id: str, stage: str, status: str, error: Optional[str] = None,
                    *, claim_token: Optional[str] = None) -> None:
        """记录/更新某任务某阶段状态（upsert）。失败不阻断摄取主流程。"""
        try:
            with short_transaction(self.db_path) as conn:
                fence = ""
                params: List[Any] = [task_id, stage, status, (error or "")[:500] if error else None, _now_iso()]
                if claim_token is not None:
                    fence = " WHERE EXISTS (SELECT 1 FROM knowledge_ingress_events"
                    fence += " WHERE task_id=? AND status != 'cancelled' AND claim_token=?)"
                    params.extend([task_id, claim_token])
                conn.execute(
                    "INSERT INTO knowledge_ingress_spans (task_id, stage, status, error, updated_at)"
                    " VALUES (?,?,?,?,?)"
                    " ON CONFLICT(task_id, stage) DO UPDATE SET status=excluded.status,"
                    " error=excluded.error, updated_at=excluded.updated_at" + fence,
                    params,
                )
        except Exception as e:  # noqa: BLE001 - span 观测面故障绝不影响摄取
            logger.debug("record_span 失败（忽略）: %s", e)

    def get_spans(self, task_id: str, *, user_id: Optional[str] = None,
                  tenant_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """任务阶段时间线（按 SPAN_STAGES 序；未记录阶段不出现）。"""
        where, params = _observationWhere(user_id, tenant_id, alias="event")
        scoped = " AND " + where if where else ""
        with short_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT span.stage, span.status, span.error, span.updated_at"
                " FROM knowledge_ingress_spans AS span"
                " JOIN knowledge_ingress_events AS event ON event.task_id=span.task_id"
                " WHERE span.task_id=?" + scoped,
                [task_id, *params],
            ).fetchall()
        by_stage = {r["stage"]: dict(r) for r in rows}
        return [by_stage[s] for s in SPAN_STAGES if s in by_stage]

    def cancel_task(self, task_id: str, by: str = "", *,
                    user_id: Optional[str] = None,
                    tenant_id: Optional[str] = None) -> bool:
        """取消待处理/处理中的任务（stop-parse 语义 lite）。

        pending：直接标 cancelled（claim 不再取）；processing：标 cancelled，
        在飞的 worker 于 ack/nack 处被守卫拦住（不复活为 done/dead）。
        done/dead/cancelled/不存在 → False（无操作，不谎报成功）。
        """
        where, scopeParams = _observationWhere(user_id, tenant_id)
        scoped = " AND " + where if where else ""
        with short_transaction(self.db_path) as conn:
            cur = conn.execute(
                "UPDATE knowledge_ingress_events SET status='cancelled', error=?, updated_at=?"
                " WHERE task_id=? AND status IN ('pending','processing')" + scoped,
                ["cancelled_by:" + (by or "user"), _now_iso(), task_id, *scopeParams],
            )
            if cur.rowcount == 0:
                return False
            # 未完结阶段一并标 cancelled（时间线诚实：不留下永远 running 的段）
            conn.execute(
                "UPDATE knowledge_ingress_spans SET status='cancelled', updated_at=?"
                " WHERE task_id=? AND status IN ('running','pending')",
                (_now_iso(), task_id),
            )
        self.record_span(task_id, "parse", "cancelled", error="cancelled_by:" + (by or "user"))
        return True

    def is_cancelled(self, task_id: str) -> bool:
        with short_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT status FROM knowledge_ingress_events WHERE task_id=?", (task_id,)
            ).fetchone()
        return bool(row) and row["status"] == "cancelled"


# ── 单例工厂 ──────────────────────────────────────────────────────
_queue: Optional[KnowledgeIngressQueue] = None
_queue_lock = threading.Lock()


def get_ingress_queue() -> KnowledgeIngressQueue:
    global _queue
    with _queue_lock:
        if _queue is None:
            _queue = KnowledgeIngressQueue()
        return _queue


def reset_ingress_queue() -> None:
    global _queue
    with _queue_lock:
        _queue = None
