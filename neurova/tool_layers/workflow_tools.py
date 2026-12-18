# -*- coding: utf-8 -*-
"""工作流、节点、构建补偿与调度工具族。"""
from typing import Any, Dict

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["WorkflowToolsMixin"]


class WorkflowToolsMixin:
    async def _execute_workflow_agent_tool(self, params: Dict) -> Dict:
        """遗留③a：run_workflow_agent 工具实现（P2-4.2 chat→工作流闭环）。

        deps 经 neurflow_api 装配（set_workflow_agent_deps），本方法只做
        参数校验 + 信封转换。桥接失败信封（AGENT_NOT_FOUND 等）转为
        {"error": ...} 以兼容四级回退链的成败判定约定。
        """
        agent_id = (params or {}).get("agent_id")
        if not agent_id:
            return {"error": "run_workflow_agent requires params.agent_id"}

        from neurova.agent.workflow_agent import execute_workflow_agent

        inputs = (params or {}).get("inputs")
        if not isinstance(inputs, dict):
            inputs = {"message": (params or {}).get("message", "")}

        # 请求级身份透传：工作流内知识库节点引用用户级远程配置时按属主校验
        try:
            request_user_id = str(self._agent_identity()[0] or "") or None
        except Exception:  # noqa: BLE001 - 身份解析失败不阻断工具调用
            request_user_id = None

        outcome = await execute_workflow_agent(agent_id, inputs, user_id=request_user_id)
        if outcome.get("success"):
            return {
                "success": True,
                "result": outcome.get("outputs"),
                "execution_id": outcome.get("execution_id"),
            }
        return {"error": outcome.get("error") or "WORKFLOW_AGENT_EXECUTION_FAILED"}

    async def _execute_scripted_workflow(self, params: Dict) -> Dict:
        """P3-14：受限脚本化工作流（见 neurova/workflow/scripted）。

        脚本经 AST 白名单校验（禁 import/危险内建/dunder）后在受限内建
        命名空间执行；副作用只能经 ctx.callTool 走完整治理管线（本执行器
        的单工具全链路，审批/审计不旁路）；journal 逐调用落盘，
        resume_run_id 续跑复用已执行结果（副作用不重复）。
        """
        import json as _json
        import time as _time

        from neurova.workflow.scripted import WorkflowJournal, runScriptedWorkflowSubprocess

        script = str(params.get("script") or "")
        if not script.strip():
            return {"error": "缺少 script"}
        name = str(params.get("name") or "scripted")[:60]
        resumeRunId = str(params.get("resume_run_id") or "")
        try:
            timeout = float(params.get("timeout") or 120.0)
        except (TypeError, ValueError):
            timeout = 120.0

        runId = resumeRunId or f"{name}_{int(_time.time())}"
        journal = WorkflowJournal(runId)
        resumeRows = journal.readRows() if resumeRunId else None

        async def _callTool(toolName: str, toolParams: Dict) -> Dict:
            # 子调用走完整 execute 管道（治理/审批/hooks/幂等/重试/账本全链）
            sub = await self.execute(str(toolName), dict(toolParams or {}))
            text = _json.dumps(sub, ensure_ascii=False, default=str)
            if len(text) > 100_000:
                sub = {
                    "success": bool(sub.get("success")) if isinstance(sub, dict) else False,
                    "truncated": True,
                    "preview": text[:2000],
                }
            return sub

        result = await runScriptedWorkflowSubprocess(
            script, _callTool, journal, resumeRows=resumeRows, timeout=timeout
        )
        result["run_id"] = runId
        return result

    async def _execute_custom_node_create(self, params: Dict) -> Dict:
        spec = params.get("spec")
        if not isinstance(spec, dict):
            return {"success": False, "error": "spec 必须是对象"}
        session, error = self._currentBuildSession()
        if error is not None:
            return error
        try:
            from neurova.collaboration.neurflow.custom_nodes import (
                CustomNodeError,
                get_custom_node_service,
            )

            user_id, _ = self._agent_identity()
            node = get_custom_node_service().create_node(
                spec,
                created_by=str(user_id or ""),
                status="draft",
                batch_id=session.batch_id,
            )
            return {"success": True, "node": self._customNodeSummary(node)}
        except CustomNodeError as exc:
            return {"success": False, "code": exc.code, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"创建自定义节点失败: {exc}"}

    async def _execute_custom_node_update(self, params: Dict) -> Dict:
        node_type = str(params.get("node_type") or "").strip()
        spec = params.get("spec")
        if not node_type or not isinstance(spec, dict):
            return {"success": False, "error": "需要 node_type 与 spec 对象"}
        session, error = self._currentBuildSession()
        if error is not None:
            return error
        try:
            from neurova.collaboration.neurflow.custom_nodes import (
                CustomNodeError,
                get_custom_node_service,
            )

            service = get_custom_node_service()
            existing = service.get_node(node_type)
            if existing is None:
                return {"success": False, "error": f"节点不存在: {node_type}"}
            if existing.status != "draft":
                return {"success": False, "error": "只允许更新 draft 节点；active 节点需新批次/审批"}
            if existing.batch_id != session.batch_id:
                return {"success": False, "error": "只能更新本构建批次的 draft 节点"}
            node = service.update_node(node_type, spec)
            return {"success": True, "node": self._customNodeSummary(node)}
        except CustomNodeError as exc:
            return {"success": False, "code": exc.code, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"更新自定义节点失败: {exc}"}

    async def _execute_custom_node_activate(self, params: Dict) -> Dict:
        node_type = str(params.get("node_type") or "").strip()
        if not node_type:
            return {"success": False, "error": "需要 node_type"}
        session, error = self._currentBuildSession()
        if error is not None:
            return error
        try:
            from neurova.collaboration.neurflow.custom_nodes import (
                CustomNodeError,
                get_custom_node_service,
            )

            service = get_custom_node_service()
            existing = service.get_node(node_type)
            if existing is None:
                return {"success": False, "error": f"节点不存在: {node_type}"}
            if existing.batch_id != session.batch_id:
                return {"success": False, "error": "只能激活本构建批次的 draft 节点"}
            wasActive = existing.status == "active"
            node = service.activate_node(node_type)
            if not wasActive:
                self._journalNodeActivation(node_type)
            return {"success": True, "node": self._customNodeSummary(node)}
        except CustomNodeError as exc:
            return {"success": False, "code": exc.code, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"激活自定义节点失败: {exc}"}

    async def _execute_custom_node_delete(self, params: Dict) -> Dict:
        node_type = str(params.get("node_type") or "").strip()
        if not node_type:
            return {"success": False, "error": "需要 node_type"}
        session, error = self._currentBuildSession()
        if error is not None:
            return error
        try:
            from neurova.collaboration.neurflow.custom_nodes import (
                CustomNodeError,
                get_custom_node_service,
            )

            service = get_custom_node_service()
            existing = service.get_node(node_type)
            if existing is None:
                return {"success": False, "error": f"节点不存在: {node_type}"}
            if existing.status != "draft":
                return {"success": False, "error": "只允许删除 draft 节点；active 节点先停用/新批次处理"}
            if existing.batch_id != session.batch_id:
                return {"success": False, "error": "只能删除本构建批次的 draft 节点"}
            if not service.delete_node(node_type):
                return {"success": False, "error": f"删除失败: {node_type}"}
            return {"success": True, "node_type": node_type}
        except CustomNodeError as exc:
            return {"success": False, "code": exc.code, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"删除自定义节点失败: {exc}"}

    async def _execute_workflow_definition_get(self, params: Dict) -> Dict:
        workflow_id = str(params.get("workflow_id") or "").strip()
        if not workflow_id:
            return {"success": False, "code": "invalid_params", "error": "缺少 workflow_id"}
        user_id, _ = self._agent_identity()
        try:
            from neurova.collaboration.neurflow.workflow_definition_editor import (
                getWorkflowDefinition,
            )

            return getWorkflowDefinition(workflow_id, actorId=str(user_id or ""))
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"读取工作流定义失败: {exc}"}

    async def _execute_workflow_definition_update(self, params: Dict) -> Dict:
        workflow_id = str(params.get("workflow_id") or "").strip()
        if not workflow_id:
            return {"success": False, "code": "invalid_params", "error": "缺少 workflow_id"}
        batch_id, error = self._workflowBatchId(params)
        if error is not None:
            return error
        user_id, _ = self._agent_identity()
        try:
            from neurova.collaboration.neurflow.workflow_definition_editor import (
                getWorkflowDefinitionStorage,
                updateWorkflowDefinition,
            )

            storage = getWorkflowDefinitionStorage()
            oldVersion = storage.get_workflow_version_number(workflow_id)
            result = updateWorkflowDefinition(
                workflow_id,
                nodes=params.get("nodes"),
                edges=params.get("edges"),
                baseVersion=params.get("base_version"),
                actorId=str(user_id or ""),
                batchId=batch_id,
                note=str(params.get("note") or ""),
                storage=storage,
            )
            if result.get("success"):
                self._journalWorkflowUpdate(workflow_id, oldVersion)
            return result
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"修改工作流定义失败: {exc}"}

    async def _execute_workflow_definition_duplicate(self, params: Dict) -> Dict:
        workflow_id = str(params.get("workflow_id") or "").strip()
        if not workflow_id:
            return {"success": False, "code": "invalid_params", "error": "缺少 workflow_id"}
        batch_id, error = self._workflowBatchId(params)
        if error is not None:
            return error
        user_id, _ = self._agent_identity()
        try:
            from neurova.collaboration.neurflow.workflow_definition_editor import (
                duplicateWorkflowDefinition,
            )

            return duplicateWorkflowDefinition(
                workflow_id,
                name=str(params.get("name") or ""),
                actorId=str(user_id or ""),
                batchId=batch_id,
            )
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"复制工作流草稿失败: {exc}"}

    async def _execute_workflow_rollback(self, params: Dict) -> Dict:
        workflow_id = str(params.get("workflow_id") or "").strip()
        if not workflow_id:
            return {"success": False, "code": "invalid_params", "error": "缺少 workflow_id"}
        batch_id, error = self._workflowBatchId(params)
        if error is not None:
            return error
        user_id, _ = self._agent_identity()
        try:
            from neurova.collaboration.neurflow.workflow_definition_editor import (
                rollbackWorkflowDefinition,
            )

            return rollbackWorkflowDefinition(
                workflow_id,
                targetVersion=params.get("target_version"),
                actorId=str(user_id or ""),
                batchId=batch_id,
            )
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"回滚工作流失败: {exc}"}

    async def _execute_workflow_publish(self, params: Dict) -> Dict:
        workflow_id = str(params.get("workflow_id") or "").strip()
        if not workflow_id:
            return {"success": False, "code": "invalid_params", "error": "缺少 workflow_id"}
        batch_id, error = self._workflowBatchId(params)
        if error is not None:
            return error
        user_id, _ = self._agent_identity()
        try:
            from neurova.collaboration.neurflow.workflow_definition_editor import (
                publishWorkflowDefinition,
            )

            return publishWorkflowDefinition(
                workflow_id,
                actorId=str(user_id or ""),
                batchId=batch_id,
                note=str(params.get("note") or ""),
            )
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"发布工作流失败: {exc}"}

    async def _execute_workflow_execute(self, params: Dict) -> Dict:
        workflow_id = str(params.get("workflow_id") or "").strip()
        if not workflow_id:
            return {"success": False, "code": "invalid_params", "error": "缺少 workflow_id"}
        inputs = params.get("inputs")
        if inputs is not None and not isinstance(inputs, dict):
            return {"success": False, "code": "invalid_params", "error": "inputs 必须是对象"}
        user_id, agent_id = self._agent_identity()
        try:
            from neurova.collaboration.neurflow.workflow_definition_editor import (
                executeWorkflowDefinition,
            )

            return await executeWorkflowDefinition(
                workflow_id,
                inputs=inputs or {},
                allowDraft=bool(params.get("allow_draft")),
                actorId=str(user_id or ""),
                actorAgentId=str(agent_id or "") or None,
                sessionId=self._canvas_session_id() or "",
            )
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"执行工作流失败: {exc}"}

    async def _execute_node_env_preflight(self, params: Dict) -> Dict:
        types = params.get("types")
        if isinstance(types, str):
            types = [types]
        if not isinstance(types, list) or not [item for item in types if str(item).strip()]:
            return {"success": False, "code": "invalid_params", "error": "需要非空的 types 列表"}
        try:
            from neurova.collaboration.neurflow.env_preflight import preflightNodeEnv

            return preflightNodeEnv(types)
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"环境预检失败: {exc}"}

    async def _execute_workflow_repair(self, params: Dict) -> Dict:
        workflow_id = str(params.get("workflow_id") or "").strip()
        canvas_id = str(params.get("canvas_id") or "").strip()
        if bool(workflow_id) == bool(canvas_id):
            return {
                "success": False,
                "code": "invalid_params",
                "error": "workflow_id 与 canvas_id 必须且只能提供一个",
            }
        inputs = params.get("inputs")
        if inputs is not None and not isinstance(inputs, dict):
            return {"success": False, "code": "invalid_params", "error": "inputs 必须是对象"}
        max_rounds = params.get("max_rounds", 5)
        try:
            max_rounds = int(max_rounds)
        except (TypeError, ValueError):
            return {"success": False, "code": "invalid_params", "error": "max_rounds 必须是 1-5"}
        if not 1 <= max_rounds <= 5:
            return {"success": False, "code": "invalid_params", "error": "max_rounds 必须是 1-5"}
        batch_id, error = self._workflowBatchId(params)
        if error is not None:
            return error
        user_id, agent_id = self._agent_identity()
        try:
            from neurova.collaboration.neurflow.workflow_repair import (
                WorkflowRepairSupervisor,
            )

            supervisor = WorkflowRepairSupervisor(
                allowCommit=self._repairCommitAllowed(),
                allowReplacements=bool(params.get("allow_replacements")),
                maxRounds=max_rounds,
            )
            return await supervisor.repair(
                workflowId=workflow_id or None,
                canvasId=canvas_id or None,
                inputs=inputs or {},
                commit=bool(params.get("commit", True)),
                actorId=str(user_id or ""),
                actorAgentId=str(agent_id or "") or None,
                sessionId=self._canvas_session_id() or "",
                batchId=batch_id,
            )
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"工作流自愈失败: {exc}"}

    async def _execute_build_batch_compensate(self, params: Dict) -> Dict:
        batch_id = str(params.get("batch_id") or "").strip() or self._journalBatchId()
        if not batch_id:
            return {
                "success": False,
                "code": "invalid_params",
                "error": "缺少 batch_id，且当前没有构建会话批次",
            }
        user_id, _ = self._agent_identity()
        try:
            from neurova.build_mode.batch_compensate import compensateBuildBatch

            return await compensateBuildBatch(
                batch_id,
                actorId=str(user_id or ""),
                sessionId=self._canvas_session_id() or "",
            )
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"批次补偿失败: {exc}"}

    async def _execute_sync_nodes(self, params: Dict) -> Dict:
        """把节点适配器同步进当前进程注册表（幂等）。"""
        scope = str(params.get("scope") or "all").strip().lower()
        try:
            from neurova.collaboration.neurflow.adapters import (
                sync_mcp,
                sync_skills,
                sync_tools,
            )
            from neurova.collaboration.neurflow.node_registry import get_node_registry

            registry = get_node_registry()
            if scope == "all":
                counts = registry.sync_all()
            elif scope == "tools":
                counts = {"tools": sync_tools(registry)}
            elif scope == "skills":
                counts = {"skills": sync_skills(registry)}
            elif scope == "mcp":
                counts = {"mcp": sync_mcp(registry)}
            elif scope == "custom":
                from neurova.collaboration.neurflow.custom_nodes import get_custom_node_service

                counts = {"custom": get_custom_node_service().load_into_registry(registry)}
            elif scope in ("commerce", "drama", "comfyui"):
                if scope == "commerce":
                    from neurova.collaboration.neurflow.commerce_nodes import register_commerce_nodes

                    counts = {"commerce": register_commerce_nodes(registry)}
                elif scope == "drama":
                    from neurova.collaboration.neurflow.drama_nodes import register_drama_nodes

                    counts = {"drama": register_drama_nodes(registry)}
                else:
                    from neurova.collaboration.neurflow.comfyui_nodes import register_comfyui_nodes

                    counts = {"comfyui": register_comfyui_nodes(registry)}
            else:
                return {"success": False, "error": f"未知同步范围: {scope}"}
            return {
                "success": True,
                "scope": scope,
                "counts": counts,
                "registered": len(registry.list_all()),
            }
        except Exception as exc:  # noqa: BLE001 - 同步失败如实返回
            logger.warning("sync_nodes 失败: %s", exc)
            return {"success": False, "error": f"sync_nodes 失败: {exc}"}

    async def _execute_schedule_task(self, params: Dict) -> Dict:
        """创建/查看/取消平台定时任务（Agent 自建持续任务）。

        只允许操作当前 Agent 自己的任务；有任务落库后拉起调度线程，
        进程重启则由启动装配按 pending 任务恢复。
        """
        action = str(params.get("action") or "").strip().lower()
        try:
            from neurova.collaborate.workflow.models import ScheduledTask, compute_next_run
            from neurova.collaborate.workflow.scheduler import (
                ensure_scheduler_running,
                get_scheduler,
                register_action_handlers,
            )
        except Exception as e:  # noqa: BLE001 - 调度器不可用要如实报错
            return {"success": False, "error": f"调度器不可用: {e}"}

        scheduler = get_scheduler()
        try:
            register_action_handlers(scheduler)
        except Exception as e:  # noqa: BLE001 - 注册失败不得让工具看起来可用
            return {"success": False, "error": f"调度处理器注册失败: {e}"}

        user_id, agent_id = self._agent_identity()
        current_agent = str(agent_id or "default")

        if action == "create":
            requested = str(params.get("agent_id") or "").strip()
            if requested and requested != current_agent:
                return {
                    "success": False,
                    "error": f"只能给自己创建定时任务（当前 {current_agent}，收到 {requested}）",
                }

            cron = str(params.get("cron_expression") or "").strip()
            interval_raw = params.get("interval_seconds")
            interval = None
            if interval_raw not in (None, ""):
                try:
                    interval = int(interval_raw)
                except (TypeError, ValueError):
                    return {"success": False, "error": "interval_seconds 必须是整数秒"}
                if interval <= 0:
                    return {"success": False, "error": "interval_seconds 必须大于 0"}
            if not cron and interval is None:
                return {"success": False, "error": "create 需要 cron_expression 或 interval_seconds"}

            workflow_id = str(params.get("workflow_id") or "").strip()
            canvas_id = str(params.get("canvas_id") or "").strip()
            message = str(params.get("message") or "").strip()
            if canvas_id:
                # 定时执行会以系统身份读画布；建任务时先按属主校验，
                # 防知道 id 就能把别人的画布挂上定时器。
                try:
                    from neurova.collaboration.canvas_store import get_canvas_store

                    record = get_canvas_store().get(canvas_id, requester_id=None)
                except Exception as e:  # noqa: BLE001 - 读取失败按不可用处理
                    return {"success": False, "error": f"画布读取失败: {e}"}
                if record is None:
                    return {"success": False, "error": f"画布不存在: {canvas_id}"}
                owner = str(record.get("user_id") or "default")
                if owner not in ("default", str(user_id or "")):
                    return {
                        "success": False,
                        "error": "只能给自己的画布创建定时任务",
                    }
                targetAction = "run_canvas"
                taskParams = {"canvas_id": canvas_id, "user_id": user_id}
            elif workflow_id:
                targetAction = "run_workflow"
                taskParams = {"workflow_id": workflow_id, "user_id": user_id}
            elif message:
                targetAction = "send_message"
                taskParams = {"message": message}
            else:
                return {
                    "success": False,
                    "error": "create 需要 message / workflow_id / canvas_id 之一",
                }

            max_runs = params.get("max_runs")
            if max_runs not in (None, ""):
                try:
                    max_runs = int(max_runs)
                except (TypeError, ValueError):
                    return {"success": False, "error": "max_runs 必须是整数"}
                if max_runs <= 0:
                    return {"success": False, "error": "max_runs 必须大于 0"}

            task = ScheduledTask(
                name=str(params.get("name") or "定时任务").strip() or "定时任务",
                description=str(params.get("description") or ""),
                interval_seconds=interval,
                cron_expression=cron or None,
                agent_id=current_agent,
                action=targetAction,
                parameters=taskParams,
                max_runs=max_runs if max_runs not in (None, "") else None,
            )
            if cron:
                task.next_run_at = compute_next_run(cron_expression=cron)
                if task.next_run_at is None:
                    return {
                        "success": False,
                        "error": f"cron 表达式无法解析（需要 5 段：分 时 日 月 周）: {cron!r}",
                    }
            else:
                task.next_run_at = compute_next_run(interval_seconds=interval)
            if not scheduler.add_task(task):
                return {"success": False, "error": "任务添加失败（ID 冲突）"}
            ensure_scheduler_running(scheduler)
            logger.info(
                "schedule_task created: %s (%s, %s)", task.task_id, task.name, targetAction
            )
            return {"success": True, "task": task.to_dict()}

        if action == "list":
            tasks = [
                task.to_dict()
                for task in scheduler.list_tasks()
                if (task.agent_id or current_agent) == current_agent
            ]
            return {"success": True, "tasks": tasks, "count": len(tasks)}

        if action == "cancel":
            task_id = str(params.get("task_id") or "").strip()
            if not task_id:
                return {"success": False, "error": "cancel 需要 task_id"}
            task = scheduler.get_task(task_id)
            if task is None:
                return {"success": False, "error": f"任务不存在: {task_id}"}
            if task.agent_id and task.agent_id != current_agent:
                return {
                    "success": False,
                    "error": "只能取消自己 Agent 的定时任务",
                    "task": task.to_dict(),
                }
            cancelled = scheduler.cancel_task(task_id)
            if cancelled is None:
                return {"success": False, "error": f"任务取消失败: {task_id}"}
            return {"success": True, "task": cancelled.to_dict()}

        # P3-14 对照补齐：定时任务全生命周期（改/删/暂停/恢复）
        if action in ("pause", "resume"):
            task_id = str(params.get("task_id") or "").strip()
            if not task_id:
                return {"success": False, "error": f"{action} 需要 task_id"}
            task = scheduler.get_task(task_id)
            if task is None:
                return {"success": False, "error": f"任务不存在: {task_id}"}
            if task.agent_id and task.agent_id != current_agent:
                return {
                    "success": False,
                    "error": "只能操作自己 Agent 的定时任务",
                    "task": task.to_dict(),
                }
            paused = (
                scheduler.pause_task(task_id)
                if action == "pause"
                else scheduler.resume_task(task_id)
            )
            if paused is None:
                return {"success": False, "error": f"任务{action}失败（状态不允许）: {task_id}"}
            return {"success": True, "task": paused.to_dict()}

        if action == "update":
            task_id = str(params.get("task_id") or "").strip()
            if not task_id:
                return {"success": False, "error": "update 需要 task_id"}
            task = scheduler.get_task(task_id)
            if task is None:
                return {"success": False, "error": f"任务不存在: {task_id}"}
            if task.agent_id and task.agent_id != current_agent:
                return {
                    "success": False,
                    "error": "只能更新自己 Agent 的定时任务",
                    "task": task.to_dict(),
                }
            updates = {
                key: params.get(key)
                for key in ("name", "description", "cron_expression", "interval_seconds", "max_runs")
                if key in params
            }
            try:
                updated = scheduler.update_task(task_id, updates)
            except ValueError as e:
                return {"success": False, "error": str(e)}
            if updated is None:
                return {"success": False, "error": f"任务更新失败: {task_id}"}
            return {"success": True, "task": updated.to_dict()}

        if action == "delete":
            task_id = str(params.get("task_id") or "").strip()
            if not task_id:
                return {"success": False, "error": "delete 需要 task_id"}
            task = scheduler.get_task(task_id)
            if task is None:
                return {"success": False, "error": f"任务不存在: {task_id}"}
            if task.agent_id and task.agent_id != current_agent:
                return {
                    "success": False,
                    "error": "只能删除自己 Agent 的定时任务",
                    "task": task.to_dict(),
                }
            if not scheduler.remove_task(task_id):
                return {"success": False, "error": f"任务删除失败: {task_id}"}
            return {"success": True, "deleted": True, "task_id": task_id}

        return {
            "success": False,
            "error": f"未知 action: {action!r}（create / list / cancel / update / delete / pause / resume）",
        }

    async def _execute_orchestrate_tools(self, params: Dict) -> Dict:
        """多步编排入口（DAG 工具编排器 `ToolOrchestrator` 的生产消费方）。

        编排器只做声明解析、分层与结果汇总，**执行一律回到本咽喉**：每个步进经
        `_execute_single_tool` 走同一管道，于是整条链的每一跳都拿到票据、
        `on_tool_executed`、治理预检、hooks 与 per-tool 超时——与单工具调用同口径。

        自嵌套（步进里再点名 `orchestrate_tools`）会让编排器在自身执行链上无限递归，
        故在入口 fail-closed 拒绝并点名工具名。
        """
        orchestrator = getattr(self._agent, "tool_orchestrator", None)
        if orchestrator is None:
            return {"success": False, "error": "工具编排器未装配（Agent 初始化失败），无法执行多步编排"}

        raw_steps = params.get("steps")
        goal = str(params.get("goal") or "").strip()
        # G2 目标写入面 ②：编排目标派生成本轮目标（既有入口，不新增暴露面）。
        # 归一仍是 turn_context 单点；解析不出目标时不写（不猜目标）。
        if goal and not raw_steps:
            from neurova.core.turn_context import set_turn_goal

            set_turn_goal({"statement": goal, "successCriteria": []})
        if not raw_steps and not goal:
            return {
                "success": False,
                "error": "缺少 steps 或 goal 参数：多步编排需要显式步骤表或一句可规划的目标",
            }
        if raw_steps:
            try:
                steps = orchestrator.normalize_steps(raw_steps)
            except ValueError as invalid:
                return {"success": False, "error": str(invalid)}
        else:
            steps = orchestrator.build_plan_from_goal(goal)
            if not steps:
                return {
                    "success": False,
                    "error": f"目标无法规划出执行计划（读不懂或能力图无承接工具）: {goal}",
                }
            steps = orchestrator.normalize_steps(steps)

        nested = sorted(
            {step.tool_name for step in steps if step.tool_name == "orchestrate_tools"}
        )
        if nested:
            return {
                "success": False,
                "error": (
                    "拒绝自嵌套编排：步进不得再点名 orchestrate_tools"
                    "（会在同一条执行链上无限递归）"
                ),
            }

        from neurova.core.turn_context import get_turn_user_input

        try:
            goal = get_turn_user_input() or "多步工具编排"
        except Exception:  # noqa: BLE001 - 非轮次上下文（脚本/评测）按通用目标
            goal = "多步工具编排"

        # 执行器由 Agent 装配期一次性注入（指向同一个咽喉），此处**不再改写**——
        # 每轮重新 set_executor 会在 Agent 级共享对象上做无谓写，且写的是同一等价体。
        result = await orchestrator.orchestrate(goal, tool_plan=steps)

        payload = result.to_dict()
        payload["success"] = result.status.value == "completed"
        if not payload["success"]:
            payload["error"] = result.error or "编排未全部完成"
        return payload

    @staticmethod
    def _customNodeSummary(node: Any) -> Dict:
        return {
            "type": node.type,
            "label": node.label,
            "description": node.description,
            "category": node.category,
            "tier": node.tier,
            "status": node.status,
            "batch_id": getattr(node, "batch_id", None),
            "env_requirements": list(getattr(node, "env_requirements", []) or []),
            "version": node.version,
        }

    def _currentBuildSession(self):
        from neurova.build_mode import get_build_session_manager
        from neurova.core.build_context import getCurrentBuildSessionId

        session_id = str(getCurrentBuildSessionId() or "").strip()
        if not session_id:
            return None, {"success": False, "error": "自定义节点工具只在构建会话内可用：缺少 build_session_id"}
        session = get_build_session_manager().get(session_id)
        if session is None:
            return None, {"success": False, "error": "构建会话不存在"}
        if not session.batch_id:
            return None, {"success": False, "error": "构建会话尚未批准，没有批次 ID"}
        return session, None

    def _workflowBatchId(self, params: Dict) -> tuple:
        """解析构建批次：有构建会话时必须与会话批次一致，无会话时用显式参数。"""
        requested = str((params or {}).get("batch_id") or "").strip()
        try:
            from neurova.core.build_context import getCurrentBuildSessionId

            session_id = str(getCurrentBuildSessionId() or "").strip()
        except Exception:  # noqa: BLE001
            session_id = ""
        if not session_id:
            return requested, None
        try:
            from neurova.build_mode import get_build_session_manager

            session = get_build_session_manager().get(session_id)
        except Exception as exc:  # noqa: BLE001
            return "", {"success": False, "error": f"构建会话不可用: {exc}"}
        if session is None or not session.batch_id:
            return "", {"success": False, "error": "构建会话不存在或尚未批准，没有批次 ID"}
        if requested and requested != session.batch_id:
            return "", {
                "success": False,
                "code": "batch_mismatch",
                "error": f"批次 ID 不匹配：会话批次为 {session.batch_id}，收到 {requested}",
            }
        return session.batch_id, None

    def _repairCommitAllowed(self) -> bool:
        """提交已发布目标需要已批准构建会话或显式环境武装。"""
        import os

        if os.environ.get("NEUROVA_NODE_REPAIR_COMMIT") == "1":
            return True
        try:
            from neurova.core.build_context import getCurrentBuildSessionId

            session_id = str(getCurrentBuildSessionId() or "").strip()
            if not session_id:
                return False
            from neurova.build_mode import get_build_session_manager

            session = get_build_session_manager().get(session_id)
            return bool(
                session
                and session.status in ("approved", "building")
                and session.batch_id
            )
        except Exception:  # noqa: BLE001 - 解析失败按未授权处理
            return False

    def _journalBatchId(self) -> str:
        """当前构建批次的 batch_id；无构建会话返回空（不写补偿日志）。"""
        try:
            from neurova.core.build_context import getCurrentBuildSessionId

            session_id = str(getCurrentBuildSessionId() or "").strip()
            if not session_id:
                return ""
            from neurova.build_mode import get_build_session_manager

            session = get_build_session_manager().get(session_id)
            return str(getattr(session, "batch_id", "") or "") if session else ""
        except Exception:  # noqa: BLE001 - 日志缺失不阻断画布写入
            return ""

    def _journalCanvasUndo(self, canvas_id: str) -> None:
        batch_id = self._journalBatchId()
        if not batch_id or not canvas_id:
            return
        try:
            from neurova.build_mode.batch_journal import recordCompensation
            from neurova.collaboration.canvas_store import get_canvas_store

            record = get_canvas_store().get(canvas_id)
            if record is None:
                return
            user_id, _ = self._agent_identity()
            recordCompensation(
                batch_id,
                surface="canvas",
                action="restore_canvas",
                payload={
                    "canvas_id": canvas_id,
                    "nodes": record.get("nodes") or [],
                    "edges": record.get("edges") or [],
                },
                actor=str(user_id or ""),
            )
        except Exception as exc:  # noqa: BLE001 - 补偿不可得要不阻断主写入
            logger.warning("画布批次补偿日志写入失败 %s: %s", canvas_id, exc)

    def _journalCanvasCreated(self, canvas_id: str) -> None:
        batch_id = self._journalBatchId()
        if not batch_id or not canvas_id:
            return
        try:
            from neurova.build_mode.batch_journal import recordCompensation

            user_id, _ = self._agent_identity()
            recordCompensation(
                batch_id,
                surface="canvas",
                action="delete_canvas",
                payload={"canvas_id": canvas_id},
                actor=str(user_id or ""),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("画布创建补偿日志写入失败 %s: %s", canvas_id, exc)

    def _journalNodeActivation(self, node_type: str) -> None:
        batch_id = self._journalBatchId()
        if not batch_id or not node_type:
            return
        try:
            from neurova.build_mode.batch_journal import recordCompensation

            user_id, _ = self._agent_identity()
            recordCompensation(
                batch_id,
                surface="node",
                action="deactivate_node",
                payload={"node_type": node_type},
                actor=str(user_id or ""),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("节点激活补偿日志写入失败 %s: %s", node_type, exc)

    def _journalWorkflowUpdate(self, workflow_id: str, oldVersion: int) -> None:
        batch_id = self._journalBatchId()
        if not batch_id or not workflow_id or int(oldVersion or 0) <= 0:
            return
        try:
            from neurova.build_mode.batch_journal import recordCompensation

            user_id, _ = self._agent_identity()
            recordCompensation(
                batch_id,
                surface="workflow",
                action="rollback_workflow",
                payload={
                    "workflow_id": workflow_id,
                    "target_version": int(oldVersion),
                    "batch_id": batch_id,
                },
                actor=str(user_id or ""),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("工作流更新补偿日志写入失败 %s: %s", workflow_id, exc)
