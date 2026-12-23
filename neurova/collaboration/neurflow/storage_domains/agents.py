# -*- coding: utf-8 -*-
"""Neurflow Agent 注册信息领域。"""
from __future__ import annotations

import json
import sqlite3
from typing import List, Optional

from ..models import AgentInfo


class AgentStorageMixin:
    """Agent 注册信息领域 mixin"""

    def save_agent(self, agent: AgentInfo) -> bool:
        """
        保存 Agent 信息

        Args:
            agent: Agent 信息对象

        Returns:
            bool: 保存是否成功
        """
        if not agent.agent_id:
            raise ValueError("Agent ID 不能为空")

        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO agents 
                    (agent_id, name, role, config_json, flow_id, created_at,
                     archived_at, status, capabilities_json, metadata_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        agent.agent_id,
                        agent.name,
                        agent.role,
                        json.dumps(agent.config, ensure_ascii=False),
                        agent.flow_id,
                        agent.created_at,
                        agent.archived_at,
                        agent.status,
                        json.dumps(agent.capabilities, ensure_ascii=False),
                        json.dumps(agent.metadata, ensure_ascii=False),
                    ),
                )
                self._conn.commit()
                return True
            except Exception as e:
                self._conn.rollback()
                raise e

    def get_agent(self, agent_id: str) -> Optional[AgentInfo]:
        """
        获取 Agent 信息

        Args:
            agent_id: Agent ID

        Returns:
            AgentInfo 或 None
        """
        with self._lock:
            cursor = self._conn.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,))
            row = cursor.fetchone()
            if not row:
                return None

            return self._row_to_agent(row)

    def list_agents(
        self,
        flow_id: Optional[str] = None,
        status: Optional[str] = None,
        include_archived: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> List[AgentInfo]:
        """
        列出 Agent 信息

        Args:
            flow_id: 按工作流过滤
            status: 按状态过滤
            include_archived: 是否包含已归档的 Agent
            limit: 返回数量限制
            offset: 偏移量

        Returns:
            Agent 信息列表
        """
        with self._lock:
            query = "SELECT * FROM agents WHERE 1=1"
            params = []

            if flow_id:
                query += " AND flow_id = ?"
                params.append(flow_id)

            if status:
                query += " AND status = ?"
                params.append(status)
            elif not include_archived:
                query += " AND status != 'archived'"

            query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])

            cursor = self._conn.execute(query, params)
            rows = cursor.fetchall()

            return [self._row_to_agent(row) for row in rows]

    def delete_agent(self, agent_id: str) -> bool:
        """
        删除 Agent 信息

        Args:
            agent_id: Agent ID

        Returns:
            bool: 删除是否成功
        """
        with self._lock:
            cursor = self._conn.execute("DELETE FROM agents WHERE agent_id = ?", (agent_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def _row_to_agent(self, row: sqlite3.Row) -> AgentInfo:
        """将数据库行转换为 AgentInfo"""
        config = json.loads(row["config_json"]) if row["config_json"] else {}
        capabilities = json.loads(row["capabilities_json"]) if row["capabilities_json"] else []
        metadata = json.loads(row["metadata_json"]) if row["metadata_json"] else {}

        return AgentInfo(
            agent_id=row["agent_id"],
            name=row["name"],
            role=row["role"],
            config=config,
            flow_id=row["flow_id"],
            created_at=row["created_at"] or 0.0,
            archived_at=row["archived_at"],
            status=row["status"] or "active",
            capabilities=capabilities,
            metadata=metadata,
        )
