# -*- coding: utf-8 -*-
"""Neurflow 工作流定义领域：CRUD、模板、搜索与可见性范围。"""
from __future__ import annotations

import json
import sqlite3
from typing import List, Optional

from neurova.core.sql_like import likePattern, likePredicate

from ..models import (
    WorkflowDefinition,
    WorkflowEdge,
    WorkflowNode,
    WorkflowStatus,
    WorkflowVariable,
)


class WorkflowStorageMixin:
    """工作流定义读写领域 mixin"""

    def _backfill_workflow_user_ids(self) -> None:
        """P0-1：存量无主工作流回填 user_id='default'（幂等，每次启动执行）。

        对齐知识库 scope 化先例：存量数据迁移到 default 私有，随后
        按 HTTP 属主语义隔离；仅回填 NULL（显式 '' 视为历史 default 行）。
        """
        self._conn.execute(
            "UPDATE workflows SET user_id='default' WHERE user_id IS NULL"
        )

    def save_workflow(self, workflow: WorkflowDefinition, user_id: Optional[str] = None) -> bool:
        """
        保存工作流定义

        Args:
            workflow: 工作流定义对象
            user_id: 属主（P0-1）。None=保留既有行的属主（更新路径）；
                新行无属主信息时归 'default'（与存量回填口径一致）

        Returns:
            bool: 保存是否成功

        Raises:
            ValueError: 当工作流数据无效时
        """
        if not workflow.id:
            raise ValueError("工作流 ID 不能为空")

        with self._lock:
            try:
                existing_row = self._conn.execute(
                    "SELECT user_id, safe_version, safe_reason, safe_at, safe_evidence_json "
                    "FROM workflows WHERE id = ?",
                    (workflow.id,),
                ).fetchone()
                if user_id is None:
                    user_id = (existing_row["user_id"] if existing_row else None) or "default"
                # 安全版本列不在 WorkflowDefinition 上，更新时沿用既有值，
                # 避免每次保存抹掉可回滚底线。
                safe_version = existing_row["safe_version"] if existing_row else None
                safe_reason = (existing_row["safe_reason"] if existing_row else "") or ""
                safe_at = (existing_row["safe_at"] if existing_row else 0) or 0
                safe_evidence = (
                    existing_row["safe_evidence_json"] if existing_row else "{}"
                ) or "{}"
                self._conn.execute(
                    """
                    INSERT INTO workflows
                    (id, name, description, version, nodes_json, edges_json,
                     variables_json, tags_json, category, author, created_at,
                     updated_at, status, template, public, metadata_json, user_id,
                     project_id, agent_id, origin, safe_version, safe_reason,
                     safe_at, safe_evidence_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name,
                        description=excluded.description,
                        version=excluded.version,
                        nodes_json=excluded.nodes_json,
                        edges_json=excluded.edges_json,
                        variables_json=excluded.variables_json,
                        tags_json=excluded.tags_json,
                        category=excluded.category,
                        author=excluded.author,
                        created_at=excluded.created_at,
                        updated_at=excluded.updated_at,
                        status=excluded.status,
                        template=excluded.template,
                        public=excluded.public,
                        metadata_json=excluded.metadata_json,
                        user_id=excluded.user_id,
                        project_id=excluded.project_id,
                        agent_id=excluded.agent_id,
                        origin=excluded.origin,
                        safe_version=excluded.safe_version,
                        safe_reason=excluded.safe_reason,
                        safe_at=excluded.safe_at,
                        safe_evidence_json=excluded.safe_evidence_json
                """,
                    (
                        workflow.id,
                        workflow.name,
                        workflow.description,
                        workflow.version,
                        json.dumps([n.__dict__ for n in workflow.nodes], ensure_ascii=False),
                        json.dumps([e.__dict__ for e in workflow.edges], ensure_ascii=False),
                        json.dumps([v.__dict__ for v in workflow.variables], ensure_ascii=False),
                        json.dumps(workflow.tags, ensure_ascii=False),
                        workflow.category,
                        workflow.author,
                        workflow.created_at,
                        workflow.updated_at,
                        workflow.status.value,
                        1 if workflow.template else 0,
                        1 if workflow.public else 0,
                        json.dumps(workflow.metadata, ensure_ascii=False),
                        user_id,
                        workflow.project_id,
                        workflow.agent_id,
                        workflow.origin or "manual",
                        safe_version,
                        safe_reason,
                        safe_at,
                        safe_evidence,
                    ),
                )
                # P2-4.4：内容变化才产生新版本（首次保存即 v1 基线，上限 20）
                self._record_version_if_changed(
                    workflow.id,
                    self._workflow_fingerprint(
                        workflow.name,
                        workflow.description,
                        json.dumps([n.__dict__ for n in workflow.nodes], ensure_ascii=False),
                        json.dumps([e.__dict__ for e in workflow.edges], ensure_ascii=False),
                        json.dumps([v.__dict__ for v in workflow.variables], ensure_ascii=False),
                    ),
                )
                self._conn.commit()
                return True
            except Exception as e:
                self._conn.rollback()
                raise e

    def get_workflow(self, workflow_id: str, requester_id: Optional[str] = None,
                     is_admin: bool = False,
                     project_ids: Optional[set] = None) -> Optional[WorkflowDefinition]:
        """
        获取工作流定义

        Args:
            workflow_id: 工作流 ID
            requester_id: 请求者（P0-1 属主语义）。None=系统内部路径
                （cron/webhook/workflow_agent 派发），不受属主限制；
                传 ID 时 owner/admin 全通过，非 owner 仅 public=1 或
                B1 项目成员（project_id ∈ project_ids）可读，
                其余返回 None（与不存在同构，防 UUID 枚举）
            is_admin: 请求者是否 admin（配合 requester_id 使用）
            project_ids: 请求者参与的项目集合（B1 项目视图可读面）

        Returns:
            WorkflowDefinition 或 None
        """
        with self._lock:
            cursor = self._conn.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,))
            row = cursor.fetchone()
            if not row:
                return None

            if requester_id is not None:
                owner = row["user_id"] or "default"
                in_project = (
                    row["project_id"] if "project_id" in row.keys() else None
                ) in (project_ids or set())
                if requester_id != owner and not is_admin and not row["public"] and not in_project:
                    return None

            return self._row_to_workflow(row)

    def getWorkflowAtVersion(
        self,
        workflowId: str,
        version: int,
        requester_id: Optional[str] = None,
        is_admin: bool = False,
        project_ids: Optional[set] = None,
    ) -> Optional[WorkflowDefinition]:
        """读取指定快照版本（只读，不切换当前定义）；可见性口径同 get_workflow。"""
        try:
            versionInt = int(version)
        except (TypeError, ValueError):
            versionInt = 0
        if versionInt < 1:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM workflows WHERE id = ?", (workflowId,)
            ).fetchone()
            if row is None:
                return None
            if requester_id is not None:
                owner = row["user_id"] or "default"
                inProject = (
                    row["project_id"] if "project_id" in row.keys() else None
                ) in (project_ids or set())
                if requester_id != owner and not is_admin and not row["public"] and not inProject:
                    return None
            snap = self._conn.execute(
                "SELECT snapshot_json FROM workflow_versions"
                " WHERE workflow_id = ? AND version = ?",
                (workflowId, versionInt),
            ).fetchone()
            if snap is None:
                return None
            name, description, nodes_json, edges_json, variables_json = json.loads(
                snap["snapshot_json"]
            )
            data = dict(row)
            data.update({
                "name": name,
                "description": description,
                "nodes_json": nodes_json,
                "edges_json": edges_json,
                "variables_json": variables_json,
            })
            return self._row_to_workflow(data)

    def delete_workflow(self, workflow_id: str, requester_id: Optional[str] = None,
                        is_admin: bool = False,
                        project_ids: Optional[set] = None) -> bool:
        """
        删除工作流定义

        Args:
            workflow_id: 工作流 ID
            requester_id: 请求者（P0-1）。None=系统内部路径不受限；
                非 owner 且非 admin → 不删并返回 False（调用方转 404）
            project_ids: B1 成员可读面——对删除无意义（成员只读），仅为
                统一调用面而接收
        """
        with self._lock:
            if requester_id is not None:
                row = self._conn.execute(
                    "SELECT user_id, public FROM workflows WHERE id = ?", (workflow_id,)
                ).fetchone()
                if not row:
                    return False
                owner = row["user_id"] or "default"
                if requester_id != owner and not is_admin:
                    return False
            cursor = self._conn.execute("DELETE FROM workflows WHERE id = ?", (workflow_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def find_subflow_references(self, workflow_id: str) -> List[str]:
        """B1 删除守卫：反查哪些工作流经 subflow 节点引用 workflow_id。

        返回引用方的 workflow id 列表（排除自身）。subflow 节点契约：
        node.type == "builtin:subflow"（兼容历史短名 "subflow"）且
        config.workflow_id == workflow_id（见 neurova/collaboration/neurflow/subflow.py）。
        """
        refs: List[str] = []
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, nodes_json FROM workflows"
                " WHERE id != ? AND " + likePredicate("nodes_json"),
                (workflow_id, likePattern('"%s"' % workflow_id)),
            ).fetchall()
        for row in rows:
            try:
                for node in json.loads(row["nodes_json"] or "[]"):
                    cfg = node.get("config") or {}
                    if node.get("type") in ("builtin:subflow", "subflow") and cfg.get("workflow_id") == workflow_id:
                        refs.append(row["id"])
                        break
            except Exception:  # noqa: BLE001 - 单行损坏不影响反查
                continue
        return refs

    @staticmethod
    def _readScopeClause(
        requester_id: Optional[str],
        is_admin: bool,
        project_ids: Optional[set],
    ):
        """工作流/模板统一读可见性片段（owner / public / 项目成员；None=系统全量）。"""
        if requester_id is None or is_admin:
            return "", []
        vis = ["user_id = ?", "public = 1"]
        vis_params: list = [requester_id]
        if project_ids:
            ph = ", ".join("?" for _ in project_ids)
            vis.append(f"project_id IN ({ph})")
            vis_params.extend(sorted(project_ids))
        return f" AND ({' OR '.join(vis)})", vis_params

    def list_workflows(
        self,
        category: Optional[str] = None,
        status: Optional[WorkflowStatus] = None,
        author: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        requester_id: Optional[str] = None,
        is_admin: bool = False,
        view: Optional[str] = None,
        project_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        project_ids: Optional[set] = None,
    ) -> List[WorkflowDefinition]:
        """
        列出工作流定义

        Args:
            category: 按分类过滤
            status: 按状态过滤
            author: 按作者过滤
            limit: 返回数量限制
            offset: 偏移量
            requester_id: 请求者（P0-1）。None=系统内部路径（返回全量）；
                传 ID 时只见自己的 + public=1 + B1 项目成员行（admin 全量）
            view: B1 三视图 personal|project|agent（personal=无项目无 agent 归属）
            project_id/agent_id: 视图细化过滤
            project_ids: 请求者参与的项目集合（B1 成员可读面）

        Returns:
            工作流定义列表
        """
        with self._lock:
            query = "SELECT * FROM workflows WHERE 1=1"
            params = []
            scope, scopeParams = self._readScopeClause(
                requester_id, is_admin, project_ids
            )
            query += scope
            params.extend(scopeParams)

            if view == "personal":
                query += " AND project_id IS NULL AND agent_id IS NULL"
            elif view == "project":
                query += " AND project_id IS NOT NULL"
            elif view == "agent":
                query += " AND agent_id IS NOT NULL"

            if project_id:
                query += " AND project_id = ?"
                params.append(project_id)

            if agent_id:
                query += " AND agent_id = ?"
                params.append(agent_id)

            if category:
                query += " AND category = ?"
                params.append(category)

            if status:
                query += " AND status = ?"
                params.append(status.value)

            if author:
                query += " AND author = ?"
                params.append(author)

            query += " ORDER BY updated_at DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])

            cursor = self._conn.execute(query, params)
            rows = cursor.fetchall()

            return [self._row_to_workflow(row) for row in rows]

    def list_templates(
        self,
        category: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        requester_id: Optional[str] = None,
        is_admin: bool = False,
        project_ids: Optional[set] = None,
    ) -> List[WorkflowDefinition]:
        """
        列出工作流模板（可见性口径与 list_workflows 同源：owner / public / 项目成员）

        Args:
            category: 按分类过滤
            limit: 返回数量限制
            offset: 偏移量
            requester_id: 请求者；None=系统内部路径（返回全量）
            is_admin: admin 全量可见
            project_ids: 请求者参与项目集合

        Returns:
            模板列表
        """
        with self._lock:
            query = "SELECT * FROM workflows WHERE template = 1"
            params = []
            scope, scopeParams = self._readScopeClause(
                requester_id, is_admin, project_ids
            )
            query += scope
            params.extend(scopeParams)

            if category:
                query += " AND category = ?"
                params.append(category)

            query += " ORDER BY updated_at DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])

            cursor = self._conn.execute(query, params)
            rows = cursor.fetchall()

            return [self._row_to_workflow(row) for row in rows]

    def search_workflows(self, query: str, requester_id: Optional[str] = None,
                         is_admin: bool = False,
                         project_ids: Optional[set] = None) -> List[WorkflowDefinition]:
        """
        搜索工作流定义

        Args:
            query: 搜索关键词
            requester_id: 请求者（P0-1，语义同 list_workflows；B1 含项目成员行）

        Returns:
            匹配的工作流定义列表
        """
        with self._lock:
            search_pattern = likePattern(query)
            scope, params = self._readScopeClause(
                requester_id, is_admin, project_ids
            )
            where = likePredicate(("name", "description", "tags_json"))
            cursor = self._conn.execute(
                f"""
                SELECT * FROM workflows
                WHERE ({where}){scope}
                ORDER BY updated_at DESC
                """,
                (search_pattern, search_pattern, search_pattern, *params),
            )

            rows = cursor.fetchall()
            return [self._row_to_workflow(row) for row in rows]

    def _row_to_workflow(self, row: sqlite3.Row) -> WorkflowDefinition:
        """将数据库行转换为 WorkflowDefinition"""
        nodes_data = json.loads(row["nodes_json"])
        edges_data = json.loads(row["edges_json"])
        variables_data = json.loads(row["variables_json"])

        nodes = [WorkflowNode(**n) for n in nodes_data]
        edges = [WorkflowEdge(**e) for e in edges_data]
        variables = [WorkflowVariable(**v) for v in variables_data]

        return WorkflowDefinition(
            id=row["id"],
            name=row["name"],
            description=row["description"] or "",
            version=row["version"] or "1.0.0",
            nodes=nodes,
            edges=edges,
            variables=variables,
            tags=json.loads(row["tags_json"]) if row["tags_json"] else [],
            category=row["category"] or "general",
            author=row["author"] or "",
            created_at=row["created_at"] or 0.0,
            updated_at=row["updated_at"] or 0.0,
            status=WorkflowStatus(row["status"]) if row["status"] else WorkflowStatus.DRAFT,
            template=bool(row["template"]),
            public=bool(row["public"]),
            metadata=json.loads(row["metadata_json"]) if row["metadata_json"] else {},
            user_id=row["user_id"] if "user_id" in row.keys() else None,
            project_id=row["project_id"] if "project_id" in row.keys() else None,
            agent_id=row["agent_id"] if "agent_id" in row.keys() else None,
            origin=(row["origin"] if "origin" in row.keys() else None) or "manual",
        )
