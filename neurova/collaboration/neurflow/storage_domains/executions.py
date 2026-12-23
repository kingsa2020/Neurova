# -*- coding: utf-8 -*-
"""Neurflow 执行实例与检查点领域。"""
from __future__ import annotations

import json
import sqlite3
from typing import List, Optional

from ..models import ExecutionInstance, NodeExecutionResult, WorkflowStatus


class ExecutionStorageMixin:
    """执行实例/检查点领域 mixin"""

    def save_checkpoint(self, instance: ExecutionInstance) -> bool:
        """保存执行实例检查点快照（节点结果/变量/状态）。"""
        import time as _time

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO execution_checkpoints
                    (execution_id, workflow_id, status, inputs_json, outputs_json,
                     node_results_json, variables_json, error, started_at,
                     finished_at, duration, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(execution_id) DO UPDATE SET
                    status=excluded.status,
                    inputs_json=excluded.inputs_json,
                    outputs_json=excluded.outputs_json,
                    node_results_json=excluded.node_results_json,
                    variables_json=excluded.variables_json,
                    error=excluded.error,
                    finished_at=excluded.finished_at,
                    duration=excluded.duration,
                    updated_at=excluded.updated_at
                """,
                (
                    instance.id,
                    instance.workflow_id,
                    instance.status.value,
                    json.dumps(instance.inputs, ensure_ascii=False),
                    json.dumps(instance.outputs, ensure_ascii=False) if instance.outputs is not None else None,
                    json.dumps(
                        {k: v.__dict__ for k, v in (instance.node_results or {}).items()},
                        ensure_ascii=False,
                    ),
                    json.dumps(instance.variables, ensure_ascii=False),
                    instance.error,
                    instance.started_at or 0.0,
                    instance.finished_at,
                    instance.duration,
                    _time.time(),
                ),
            )
            self._conn.commit()
        return True

    def get_checkpoint(self, execution_id: str) -> Optional[ExecutionInstance]:
        """按 execution_id 取检查点；不存在返回 None。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM execution_checkpoints WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
        return self._row_to_checkpoint(row) if row else None

    def list_checkpoints(self, workflow_id: str, limit: int = 10) -> list:
        """某工作流的检查点历史（倒序，Probe/审计界面用）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM execution_checkpoints WHERE workflow_id = ? "
                "ORDER BY updated_at DESC LIMIT ?",
                (workflow_id, limit),
            ).fetchall()
        return [self._row_to_checkpoint(r) for r in rows]

    def _row_to_checkpoint(self, row) -> Optional[ExecutionInstance]:
        import json as _json

        node_results = {}
        try:
            for nid, nd in _json.loads(row["node_results_json"] or "{}").items():
                node_results[nid] = NodeExecutionResult(**nd)
        except Exception:
            node_results = {}
        return ExecutionInstance(
            id=row["execution_id"],
            workflow_id=row["workflow_id"],
            status=WorkflowStatus(row["status"]),
            inputs=_json.loads(row["inputs_json"] or "{}"),
            outputs=_json.loads(row["outputs_json"]) if row["outputs_json"] else None,
            node_results=node_results,
            variables=_json.loads(row["variables_json"] or "{}"),
            started_at=row["started_at"] or 0.0,
            finished_at=row["finished_at"],
            duration=row["duration"],
            error=row["error"],
        )

    def save_execution(self, execution: ExecutionInstance) -> bool:
        """
        保存执行实例

        Args:
            execution: 执行实例对象

        Returns:
            bool: 保存是否成功
        """
        if not execution.id:
            raise ValueError("执行实例 ID 不能为空")

        with self._lock:
            try:
                # 序列化 node_results
                node_results_json = json.dumps(
                    {k: v.__dict__ for k, v in execution.node_results.items()}, ensure_ascii=False
                )

                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO executions 
                    (id, workflow_id, status, inputs_json, outputs_json,
                     node_results_json, variables_json, started_at, finished_at,
                     duration, error, agent_id, user_id, metadata_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        execution.id,
                        execution.workflow_id,
                        execution.status.value,
                        json.dumps(execution.inputs, ensure_ascii=False),
                        json.dumps(execution.outputs, ensure_ascii=False) if execution.outputs else None,
                        node_results_json,
                        json.dumps(execution.variables, ensure_ascii=False),
                        execution.started_at,
                        execution.finished_at,
                        execution.duration,
                        execution.error,
                        execution.agent_id,
                        execution.user_id,
                        json.dumps(execution.metadata, ensure_ascii=False),
                    ),
                )
                self._conn.commit()
                return True
            except Exception as e:
                self._conn.rollback()
                raise e

    def get_execution(self, execution_id: str) -> Optional[ExecutionInstance]:
        """
        获取执行实例

        Args:
            execution_id: 执行实例 ID

        Returns:
            ExecutionInstance 或 None
        """
        with self._lock:
            cursor = self._conn.execute("SELECT * FROM executions WHERE id = ?", (execution_id,))
            row = cursor.fetchone()
            if not row:
                return None

            return self._row_to_execution(row)

    def list_executions(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[WorkflowStatus] = None,
        user_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[ExecutionInstance]:
        """
        列出执行实例

        Args:
            workflow_id: 按工作流过滤
            status: 按状态过滤
            user_id: 按用户过滤
            limit: 返回数量限制
            offset: 偏移量

        Returns:
            执行实例列表
        """
        with self._lock:
            query = "SELECT * FROM executions WHERE 1=1"
            params = []

            if workflow_id:
                query += " AND workflow_id = ?"
                params.append(workflow_id)

            if status:
                query += " AND status = ?"
                params.append(status.value)

            if user_id:
                query += " AND user_id = ?"
                params.append(user_id)

            query += " ORDER BY started_at DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])

            cursor = self._conn.execute(query, params)
            rows = cursor.fetchall()

            return [self._row_to_execution(row) for row in rows]

    def _row_to_execution(self, row: sqlite3.Row) -> ExecutionInstance:
        """将数据库行转换为 ExecutionInstance"""
        inputs = json.loads(row["inputs_json"]) if row["inputs_json"] else {}
        outputs = json.loads(row["outputs_json"]) if row["outputs_json"] else None
        variables = json.loads(row["variables_json"]) if row["variables_json"] else {}
        metadata = json.loads(row["metadata_json"]) if row["metadata_json"] else {}

        # 反序列化 node_results
        node_results_data = json.loads(row["node_results_json"]) if row["node_results_json"] else {}
        node_results = {}
        for node_id, result_data in node_results_data.items():
            node_results[node_id] = NodeExecutionResult(**result_data)

        return ExecutionInstance(
            id=row["id"],
            workflow_id=row["workflow_id"],
            status=WorkflowStatus(row["status"]) if row["status"] else WorkflowStatus.DRAFT,
            inputs=inputs,
            outputs=outputs,
            node_results=node_results,
            variables=variables,
            started_at=row["started_at"] or 0.0,
            finished_at=row["finished_at"],
            duration=row["duration"],
            error=row["error"],
            agent_id=row["agent_id"],
            user_id=row["user_id"],
            metadata=metadata,
        )
