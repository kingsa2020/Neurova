# -*- coding: utf-8 -*-
"""Neurflow 触发器与 Webhook 投递领域。"""
from __future__ import annotations

import json
import sqlite3
from typing import Optional

from ..models import TriggerType, WorkflowTrigger


class TriggerStorageMixin:
    """触发器与 Webhook 投递领域 mixin"""

    @staticmethod
    def hash_trigger_secret(raw_secret: str) -> str:
        """触发器 secret 的入库 hash（sha256 hex）。绝不明文存储。"""
        import hashlib

        return hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()

    def save_trigger(self, trigger: WorkflowTrigger) -> bool:
        """保存/更新触发器。"""
        import time as _time

        now = _time.time()
        if not trigger.created_at:
            trigger.created_at = now
        trigger.updated_at = now
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO workflow_triggers
                    (id, workflow_id, type, enabled, config_json, secret_hash,
                     secret_encrypted, rate_limit_per_minute, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    workflow_id=excluded.workflow_id,
                    type=excluded.type,
                    enabled=excluded.enabled,
                    config_json=excluded.config_json,
                    secret_hash=excluded.secret_hash,
                    secret_encrypted=excluded.secret_encrypted,
                    rate_limit_per_minute=excluded.rate_limit_per_minute,
                    updated_at=excluded.updated_at
                """,
                (
                    trigger.id,
                    trigger.workflow_id,
                    trigger.type.value,
                    1 if trigger.enabled else 0,
                    json.dumps(trigger.config, ensure_ascii=False),
                    trigger.secret_hash,
                    trigger.secret_encrypted,
                    trigger.rate_limit_per_minute,
                    trigger.created_at,
                    trigger.updated_at,
                ),
            )
            self._conn.commit()
        return True

    def get_trigger(self, trigger_id: str) -> Optional[WorkflowTrigger]:
        """按 id 取触发器；不存在返回 None。"""
        with self._lock:
            cursor = self._conn.execute(
                "SELECT * FROM workflow_triggers WHERE id = ?",
                (trigger_id,),
            )
            row = cursor.fetchone()
        return self._row_to_trigger(row) if row else None

    def list_triggers_by_workflow(self, workflow_id: str) -> list:
        """列出某工作流的全部触发器。"""
        with self._lock:
            cursor = self._conn.execute(
                "SELECT * FROM workflow_triggers WHERE workflow_id = ? ORDER BY created_at",
                (workflow_id,),
            )
            rows = cursor.fetchall()
        return [self._row_to_trigger(r) for r in rows]

    def list_enabled_triggers(self, trigger_type: TriggerType) -> list:
        """列出某类型的全部启用触发器（TriggerManager 启动恢复用）。"""
        with self._lock:
            cursor = self._conn.execute(
                "SELECT * FROM workflow_triggers WHERE type = ? AND enabled = 1",
                (trigger_type.value,),
            )
            rows = cursor.fetchall()
        return [self._row_to_trigger(r) for r in rows]

    def delete_trigger(self, trigger_id: str) -> bool:
        """删除触发器；存在返回 True，不存在返回 False。"""
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM workflow_triggers WHERE id = ?",
                (trigger_id,),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def save_delivery(
        self,
        trigger_id: str,
        signature_valid: bool,
        execution_id: Optional[str],
        status_code: int,
        latency_ms: float = 0.0,
        status: Optional[str] = None,
    ) -> int:
        """记录一次 webhook 入站投递；返回行 id（P2 重试用）。

        status 缺省规则：有 execution_id → delivered；验签失败 → rejected；
        其余（执行失败/无执行）→ failed（进重试队列）。
        """
        import time as _time

        if status is None:
            if execution_id:
                status = "delivered"
            elif not signature_valid:
                status = "rejected"
            else:
                status = "failed"

        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO webhook_deliveries
                    (trigger_id, signature_valid, execution_id, status_code,
                     latency_ms, created_at, attempt, next_retry_at, status)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)
                """,
                (
                    trigger_id,
                    1 if signature_valid else 0,
                    execution_id,
                    status_code,
                    latency_ms,
                    _time.time(),
                    status,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def get_delivery(self, delivery_id: int) -> Optional[dict]:
        """按 id 取单条投递记录（P2 重试用）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM webhook_deliveries WHERE id = ?", (int(delivery_id),)
            ).fetchone()
        return dict(row) if row else None

    def list_failed_deliveries(self, limit: int = 100) -> list:
        """待重试队列：failed 且 attempt < 24 的投递（按创建时间正序）。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM webhook_deliveries
                WHERE status = 'failed' AND attempt < 24
                ORDER BY created_at ASC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_delivery_retry(
        self,
        delivery_id: int,
        attempt: int,
        next_retry_at: float,
        status: str,
        execution_id: Optional[str] = None,
    ) -> None:
        """更新投递的重试状态（attempt/next_retry_at/status，成功时补 execution_id）。"""
        with self._lock:
            self._conn.execute(
                """
                UPDATE webhook_deliveries
                SET attempt = ?, next_retry_at = ?, status = ?,
                    execution_id = COALESCE(?, execution_id)
                WHERE id = ?
                """,
                (int(attempt), float(next_retry_at), status, execution_id, int(delivery_id)),
            )
            self._conn.commit()

    def list_deliveries(self, trigger_id: str, limit: int = 50) -> list:
        """按时间倒序列出某 trigger 的投递记录。"""
        with self._lock:
            cursor = self._conn.execute(
                """
                SELECT trigger_id, signature_valid, execution_id, status_code,
                       latency_ms, created_at
                FROM webhook_deliveries WHERE trigger_id = ?
                ORDER BY created_at DESC, id DESC LIMIT ?
                """,
                (trigger_id, limit),
            )
            rows = cursor.fetchall()
        return [
            {
                "trigger_id": r["trigger_id"],
                "signature_valid": bool(r["signature_valid"]),
                "execution_id": r["execution_id"],
                "status_code": r["status_code"],
                "latency_ms": r["latency_ms"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def _row_to_trigger(self, row: sqlite3.Row) -> WorkflowTrigger:
        """数据库行 → WorkflowTrigger。"""
        return WorkflowTrigger(
            id=row["id"],
            workflow_id=row["workflow_id"],
            type=TriggerType(row["type"]),
            enabled=bool(row["enabled"]),
            config=json.loads(row["config_json"] or "{}"),
            secret_hash=row["secret_hash"],
            secret_encrypted=row["secret_encrypted"],
            rate_limit_per_minute=row["rate_limit_per_minute"],
            created_at=row["created_at"] or 0.0,
            updated_at=row["updated_at"] or 0.0,
        )
