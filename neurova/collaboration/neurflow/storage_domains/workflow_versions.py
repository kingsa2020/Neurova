# -*- coding: utf-8 -*-
"""Neurflow 工作流版本领域：内容指纹、历史快照、回滚与安全版本。"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class WorkflowVersionStorageMixin:
    """工作流版本/安全版本领域 mixin"""

    _VERSION_CAPACITY = 20

    @staticmethod
    def _workflow_fingerprint(name, description, nodes_json, edges_json, variables_json) -> str:
        """内容指纹（不含 status/updated_at——状态变化不算新版本）。"""
        return json.dumps(
            [name, description, nodes_json, edges_json, variables_json],
            ensure_ascii=False,
        )

    def _record_version_if_changed(self, workflow_id: str, fingerprint: str) -> None:
        """内容指纹与最新版本不同（或无版本）时追加新版本；超限裁剪最老。

        仅在 save_workflow 持锁区间内调用。
        """
        import time as _time

        current = self._conn.execute(
            "SELECT version, snapshot_json FROM workflow_versions "
            "WHERE workflow_id = ? ORDER BY version DESC LIMIT 1",
            (workflow_id,),
        ).fetchone()
        if current and current["snapshot_json"] == fingerprint:
            return  # 内容未变

        next_version = (current["version"] + 1) if current else 1
        self._conn.execute(
            """
            INSERT INTO workflow_versions
                (workflow_id, version, snapshot_json, commit_msg, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (workflow_id, next_version, fingerprint, "auto snapshot", _time.time()),
        )
        # 容量裁剪：仅保留最新 N 条；安全版本快照永不裁剪（否则回滚底线消失）
        self._conn.execute(
            """
            DELETE FROM workflow_versions WHERE workflow_id = ? AND version NOT IN (
                SELECT version FROM workflow_versions WHERE workflow_id = ?
                ORDER BY version DESC LIMIT ?
            ) AND version != COALESCE(
                (SELECT safe_version FROM workflows WHERE id = ?), -1
            )
            """,
            (workflow_id, workflow_id, self._VERSION_CAPACITY, workflow_id),
        )

    def list_workflow_versions(self, workflow_id: str) -> list:
        """版本历史（倒序）：version/snapshot_json/commit_msg/created_at。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT version, snapshot_json, commit_msg, created_at
                FROM workflow_versions WHERE workflow_id = ?
                ORDER BY version DESC
                """,
                (workflow_id,),
            ).fetchall()
        return [
            {
                "version": r["version"],
                "snapshot_json": r["snapshot_json"],
                "commit_msg": r["commit_msg"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def get_workflow_version_number(self, workflow_id: str) -> int:
        """当前内容版本号（B2 乐观锁基线；无版本行返回 0）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(version) AS v FROM workflow_versions WHERE workflow_id = ?",
                (workflow_id,),
            ).fetchone()
        return int(row["v"]) if row and row["v"] is not None else 0

    def rollback_workflow(self, workflow_id: str, version: int) -> bool:
        """回滚到指定历史版本。

        恢复定义内容（name/description/nodes/edges/variables）；
        状态保持当前值（避免悄悄下线已发布工作流）。
        回滚动作本身也会产生新版本（undo-friendly）。
        """
        with self._lock:
            snap = self._conn.execute(
                "SELECT snapshot_json FROM workflow_versions "
                "WHERE workflow_id = ? AND version = ?",
                (workflow_id, version),
            ).fetchone()
            current_row = self._conn.execute(
                "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
            ).fetchone()
            if not snap or not current_row:
                return False

            name, description, nodes_json, edges_json, variables_json = json.loads(
                snap["snapshot_json"]
            )
            import time as _time

            self._conn.execute(
                """
                UPDATE workflows SET name = ?, description = ?, nodes_json = ?,
                       edges_json = ?, variables_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name, description, nodes_json, edges_json,
                    variables_json, _time.time(), workflow_id,
                ),
            )
            # 回滚后的当前内容入史（与最新快照不同 → 新版本，undo-friendly）
            self._record_version_if_changed(
                workflow_id,
                self._workflow_fingerprint(
                    name, description, nodes_json, edges_json, variables_json
                ),
            )
            self._conn.commit()
        return True

    @staticmethod
    def _rowFingerprint(row: sqlite3.Row) -> str:
        """按行内当前内容算指纹（与 save_workflow 同一口径）。"""
        return WorkflowVersionStorageMixin._workflow_fingerprint(
            row["name"],
            row["description"] or "",
            row["nodes_json"] or "[]",
            row["edges_json"] or "[]",
            row["variables_json"] or "[]",
        )

    def _safeVersionFromRow(self, row: sqlite3.Row) -> Optional[Dict[str, Any]]:
        if row["safe_version"] is None:
            return None
        version = int(row["safe_version"])
        exists = self._conn.execute(
            "SELECT 1 FROM workflow_versions WHERE workflow_id = ? AND version = ?",
            (row["id"], version),
        ).fetchone()
        try:
            evidence = json.loads(row["safe_evidence_json"] or "{}")
        except (TypeError, ValueError):
            evidence = {}
        return {
            "version": version,
            "reason": row["safe_reason"] or "",
            "at": float(row["safe_at"] or 0),
            "evidence": evidence if isinstance(evidence, dict) else {},
            "valid": exists is not None,
        }

    def getSafeVersion(self, workflow_id: str) -> Optional[Dict[str, Any]]:
        """读取安全版本标记；未设置返回 None。

        valid=False 表示标记指向的快照已不存在（异常态，应重新建立基线）。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
            ).fetchone()
            if not row:
                return None
            return self._safeVersionFromRow(row)

    def setSafeVersion(
        self,
        workflow_id: str,
        version: int,
        reason: str = "",
        evidence: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """把已存在的版本快照标记为安全版本（不存在则拒绝，不伪造基线）。"""
        import time as _time

        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM workflows WHERE id = ?", (workflow_id,)
            ).fetchone()
            if not row:
                return False
            exists = self._conn.execute(
                "SELECT 1 FROM workflow_versions WHERE workflow_id = ? AND version = ?",
                (workflow_id, int(version)),
            ).fetchone()
            if not exists:
                raise ValueError(f"版本快照不存在，不能标记为安全版本: {version}")
            self._conn.execute(
                "UPDATE workflows SET safe_version = ?, safe_reason = ?, safe_at = ?, "
                "safe_evidence_json = ? WHERE id = ?",
                (
                    int(version),
                    str(reason or ""),
                    _time.time(),
                    json.dumps(evidence or {}, ensure_ascii=False, default=str),
                    workflow_id,
                ),
            )
            self._conn.commit()
            return True

    def ensureSafeVersion(
        self,
        workflow_id: str,
        reason: str = "baseline",
        evidence: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """确保工作流有一个可回滚的安全版本；必要时为当前内容补快照。

        返回 {version, reason, at, evidence, valid, created}。
        快照失败时抛异常——不拿内存内容冒充安全版本。
        """
        import time as _time

        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM workflows WHERE id = ?", (workflow_id,)
            ).fetchone()
            if not row:
                raise ValueError(f"工作流不存在: {workflow_id}")

            existing = self._safeVersionFromRow(row)
            if existing is not None and existing["valid"]:
                return {**existing, "created": False}

            fingerprint = self._rowFingerprint(row)
            self._record_version_if_changed(workflow_id, fingerprint)
            latest = self._conn.execute(
                "SELECT version FROM workflow_versions WHERE workflow_id = ? "
                "ORDER BY version DESC LIMIT 1",
                (workflow_id,),
            ).fetchone()
            if latest is None:
                raise RuntimeError(f"无法建立安全版本基线: {workflow_id}")

            now = _time.time()
            evidence_data = dict(evidence or {})
            self._conn.execute(
                "UPDATE workflows SET safe_version = ?, safe_reason = ?, safe_at = ?, "
                "safe_evidence_json = ? WHERE id = ?",
                (
                    int(latest["version"]),
                    str(reason or ""),
                    now,
                    json.dumps(evidence_data, ensure_ascii=False, default=str),
                    workflow_id,
                ),
            )
            self._conn.commit()
            return {
                "version": int(latest["version"]),
                "reason": str(reason or ""),
                "at": now,
                "evidence": evidence_data,
                "valid": True,
                "created": True,
            }

    def _backfill_workflow_safe_versions(self) -> None:
        """B6：存量已发布工作流补安全基线（幂等）。

        已有有效安全版本 → 跳过；无版本快照或快照与当前内容不一致 →
        先补当前内容快照，再把它标为安全版本。单行失败不拖垮建库。
        """
        import time as _time

        rows = self._conn.execute(
            "SELECT * FROM workflows WHERE status = 'published' "
            "AND (safe_version IS NULL OR safe_version <= 0)"
        ).fetchall()
        if not rows:
            return
        for row in rows:
            try:
                fingerprint = self._rowFingerprint(row)
                self._record_version_if_changed(row["id"], fingerprint)
                latest = self._conn.execute(
                    "SELECT version FROM workflow_versions WHERE workflow_id = ? "
                    "ORDER BY version DESC LIMIT 1",
                    (row["id"],),
                ).fetchone()
                if latest is None:
                    continue
                self._conn.execute(
                    "UPDATE workflows SET safe_version = ?, safe_reason = ?, safe_at = ?, "
                    "safe_evidence_json = ? WHERE id = ?",
                    (
                        int(latest["version"]),
                        "migration_baseline",
                        _time.time(),
                        json.dumps({"source": "migration"}, ensure_ascii=False),
                        row["id"],
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - 单行损坏不阻塞建库
                logger.warning("安全版本基线回填失败 %s: %s", row["id"], exc)
        self._conn.commit()
