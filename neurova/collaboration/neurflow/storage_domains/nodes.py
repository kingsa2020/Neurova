# -*- coding: utf-8 -*-
"""Neurflow 自定义节点定义与版本快照领域。"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Dict, List, Optional

from ..models import NodeDefinition, NodePort, SubBlockConfig


class NodeStorageMixin:
    """节点定义/节点版本领域 mixin"""

    def save_node_definition(self, node_def: NodeDefinition) -> bool:
        """
        保存节点定义

        Args:
            node_def: 节点定义对象

        Returns:
            bool: 保存是否成功
        """
        if not node_def.type:
            raise ValueError("节点类型不能为空")

        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO node_definitions 
                    (type, label, icon, category, description, sub_blocks_json,
                     inputs_json, outputs_json, source, source_id, version,
                     tags_json, deprecated, tier, executor_body_json, status, created_by,
                     idempotent, env_requirements_json, batch_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        node_def.type,
                        node_def.label,
                        node_def.icon,
                        node_def.category,
                        node_def.description,
                        json.dumps([s.__dict__ for s in node_def.sub_blocks], ensure_ascii=False),
                        json.dumps([i.__dict__ for i in node_def.inputs], ensure_ascii=False),
                        json.dumps([o.__dict__ for o in node_def.outputs], ensure_ascii=False),
                        node_def.source,
                        node_def.source_id,
                        node_def.version,
                        json.dumps(node_def.tags, ensure_ascii=False),
                        1 if node_def.deprecated else 0,
                        node_def.tier,
                        json.dumps(node_def.executor_body, ensure_ascii=False)
                        if node_def.executor_body is not None
                        else None,
                        node_def.status,
                        node_def.created_by,
                        1 if getattr(node_def, "idempotent", False) else 0,
                        json.dumps(list(getattr(node_def, "env_requirements", []) or []), ensure_ascii=False),
                        getattr(node_def, "batch_id", None),
                    ),
                )
                self._conn.commit()
                return True
            except Exception as e:
                self._conn.rollback()
                raise e

    def get_node_definition(self, node_type: str) -> Optional[NodeDefinition]:
        """
        获取节点定义

        Args:
            node_type: 节点类型

        Returns:
            NodeDefinition 或 None
        """
        with self._lock:
            cursor = self._conn.execute("SELECT * FROM node_definitions WHERE type = ?", (node_type,))
            row = cursor.fetchone()
            if not row:
                return None

            return self._row_to_node_definition(row)

    def delete_node_definition(self, node_type: str) -> bool:
        """
        删除节点定义

        Args:
            node_type: 节点类型

        Returns:
            bool: 删除是否成功
        """
        with self._lock:
            cursor = self._conn.execute("DELETE FROM node_definitions WHERE type = ?", (node_type,))
            self._conn.commit()
            return cursor.rowcount > 0

    def list_node_definitions(
        self, category: Optional[str] = None, source: Optional[str] = None, limit: int = 1000, offset: int = 0
    ) -> List[NodeDefinition]:
        """
        列出节点定义

        Args:
            category: 按分类过滤
            source: 按来源过滤
            limit: 返回数量限制
            offset: 偏移量

        Returns:
            节点定义列表
        """
        with self._lock:
            query = "SELECT * FROM node_definitions WHERE 1=1"
            params = []

            if category:
                query += " AND category = ?"
                params.append(category)

            if source:
                query += " AND source = ?"
                params.append(source)

            query += " ORDER BY type LIMIT ? OFFSET ?"
            params.extend([limit, offset])

            cursor = self._conn.execute(query, params)
            rows = cursor.fetchall()

            return [self._row_to_node_definition(row) for row in rows]

    def _row_to_node_definition(self, row: sqlite3.Row) -> NodeDefinition:
        """将数据库行转换为 NodeDefinition"""
        sub_blocks_data = json.loads(row["sub_blocks_json"])
        inputs_data = json.loads(row["inputs_json"])
        outputs_data = json.loads(row["outputs_json"])

        sub_blocks = [SubBlockConfig(**s) for s in sub_blocks_data]
        inputs = [NodePort(**i) for i in inputs_data]
        outputs = [NodePort(**o) for o in outputs_data]

        # 自定义节点扩展列（旧库迁移后恒存在，这里仍做防御性读取）
        columns = set(row.keys())
        executor_body_raw = row["executor_body_json"] if "executor_body_json" in columns else None

        return NodeDefinition(
            type=row["type"],
            label=row["label"],
            icon=row["icon"] or "",
            category=row["category"] or "",
            description=row["description"] or "",
            sub_blocks=sub_blocks,
            inputs=inputs,
            outputs=outputs,
            source=row["source"] or "builtin",
            source_id=row["source_id"],
            version=row["version"] or "1.0.0",
            tags=json.loads(row["tags_json"]) if row["tags_json"] else [],
            deprecated=bool(row["deprecated"]),
            tier=row["tier"] if "tier" in columns else None,
            idempotent=bool(row["idempotent"]) if "idempotent" in columns else False,
            env_requirements=(
                json.loads(row["env_requirements_json"])
                if "env_requirements_json" in columns and row["env_requirements_json"]
                else []
            ),
            batch_id=row["batch_id"] if "batch_id" in columns else None,
            executor_body=json.loads(executor_body_raw) if executor_body_raw else None,
            status=(row["status"] if "status" in columns else None) or "active",
            created_by=row["created_by"] if "created_by" in columns else None,
        )

    def save_node_version(
        self,
        node_type: str,
        version: int,
        snapshot: Dict[str, Any],
        created_by: Optional[str] = None,
    ) -> bool:
        """保存自定义节点的一个历史快照（更新前调用，供回滚/审计）"""
        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT INTO custom_node_versions
                    (node_type, version, snapshot_json, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        node_type,
                        version,
                        json.dumps(snapshot, ensure_ascii=False),
                        created_by,
                        time.time(),
                    ),
                )
                self._conn.commit()
                return True
            except Exception as e:
                self._conn.rollback()
                raise e

    def list_node_versions(self, node_type: str) -> List[Dict[str, Any]]:
        """列出某节点的全部历史快照（新版本在前）"""
        with self._lock:
            cursor = self._conn.execute(
                """
                SELECT version, snapshot_json, created_by, created_at
                FROM custom_node_versions
                WHERE node_type = ?
                ORDER BY version DESC
                """,
                (node_type,),
            )
            rows = cursor.fetchall()
            return [
                {
                    "version": row["version"],
                    "snapshot": json.loads(row["snapshot_json"]),
                    "created_by": row["created_by"],
                    "created_at": row["created_at"],
                }
                for row in rows
            ]
