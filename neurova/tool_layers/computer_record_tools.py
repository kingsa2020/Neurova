# -*- coding: utf-8 -*-
"""CUA 操作录制工具（P2）：start/status/stop/cancel。

停止时把捕获到的动作写成 neurflow 工作流草稿（builtin:start → builtin:agent →
builtin:end）；回放走既有 workflow_execute，不新建回放引擎。
"""

from __future__ import annotations

import time
import uuid
from typing import Dict

from neurova.computer_use import desktop_recorder
from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ComputerRecordToolsMixin:
    def _recordSessionId(self, params: Dict) -> str:
        return str(getattr(self._agent, "current_session_id", "") or "")

    def _recordIdentity(self):
        try:
            user, agent = self._agent_identity()
            return str(user or ""), str(agent or "")
        except Exception:  # noqa: BLE001
            return "", ""

    async def _execute_computer_record_workflow(self, params: Dict) -> Dict:
        action = str(params.get("action") or "").strip().lower()
        user, agent = self._recordIdentity()
        session = self._recordSessionId(params)
        if action == "start":
            result = desktop_recorder.start(
                user, session,
                name=params.get("name"),
                limit=params.get("limit") or desktop_recorder.MAX_ACTIONS,
            )
            result["note"] = "录制已开始：后续成功的桌面/浏览器变更动作会写入草稿"
        elif action == "status":
            result = desktop_recorder.status(user, session)
        elif action == "cancel":
            cancelled = desktop_recorder.cancel(user, session)
            result = {"success": True, "cancelled": cancelled, "active": False}
        elif action == "stop":
            actions = desktop_recorder.stop(user, session)
            if not actions:
                result = {
                    "success": False,
                    "code": "no_actions",
                    "error": "没有可归档的录制动作（未 start 或没有成功的变更动作）",
                }
            else:
                try:
                    result = self._saveRecordedWorkflow(user, agent, params, actions)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("保存录制工作流失败")
                    result = {"success": False, "code": "workflow_save_failed",
                              "error": f"保存工作流草稿失败: {exc}"}
        else:
            result = {
                "success": False,
                "code": "invalid_params",
                "error": "action 必须是 start/status/stop/cancel",
            }
        await self._emit_computer_event("computer_record_workflow", params, result)
        return result

    def _saveRecordedWorkflow(self, user: str, agent: str, params: Dict,
                              actions: list) -> Dict:
        """录制动作 → neurflow 草稿（单一写入面：既有定义 storage）。"""
        from neurova.collaboration.neurflow.models import WorkflowDefinition
        from neurova.collaboration.neurflow.workflow_definition_editor import (
            getWorkflowDefinitionStorage,
        )

        workflowId = uuid.uuid4().hex
        agentId = agent or "default"
        name = str(params.get("name") or "").strip() or time.strftime(
            "桌面录制 %Y-%m-%d %H:%M")
        task = desktop_recorder.buildTaskText(actions)
        definition = WorkflowDefinition.from_dict({
            "id": workflowId,
            "name": name[:120],
            "description": (
                f"由 CUA 操作录制生成（{len(actions)} 步）。"
                "回放经 builtin:agent 重新观察界面后执行；草稿含录制时的输入文本，"
                "发布前请先审阅并移除敏感内容。"
            ),
            "version": "1.0.0",
            "nodes": [
                {"id": "start", "type": "builtin:start", "position": {"x": 0, "y": 0},
                 "config": {}, "label": "开始"},
                {"id": "replay", "type": "builtin:agent", "position": {"x": 320, "y": 0},
                 "config": {"agent_id": agentId, "task": task}, "label": "重放录制步骤"},
                {"id": "end", "type": "builtin:end", "position": {"x": 640, "y": 0},
                 "config": {}, "label": "结束"},
            ],
            "edges": [
                {"id": "e-start-replay", "source": "start", "target": "replay"},
                {"id": "e-replay-end", "source": "replay", "target": "end"},
            ],
            "variables": [],
            "tags": ["desktop", "recording"],
            "category": "automation",
            "author": user or "agent",
            "status": "draft",
            "agent_id": agent or None,
            "metadata": {
                "source": "desktop_recording",
                "recorded_actions": len(actions),
                "recorded_tools": [item["tool"] for item in actions],
                "recorded_at": time.time(),
            },
        })
        storage = getWorkflowDefinitionStorage()
        if not storage.save_workflow(definition, user_id=user or None):
            return {"success": False, "code": "workflow_save_failed",
                    "error": "工作流草稿写入失败"}
        return {
            "success": True,
            "workflow_id": workflowId,
            "name": name[:120],
            "action_count": len(actions),
            "status": "draft",
            "note": "已生成 neurflow 草稿；用 workflow_execute 回放，发布前请审阅输入文本",
        }
