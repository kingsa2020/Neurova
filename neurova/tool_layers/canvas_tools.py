# -*- coding: utf-8 -*-
"""Canvas tool family and its shared call/error helpers."""
from typing import Any, Dict, Optional

from neurova.collaboration.canvas_ops import (
    CanvasOpError,
    CanvasVersionConflict,
    get_canvas_op_service,
)
from neurova.collaboration.neurflow.execution_engine import get_workflow_executor
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["CanvasToolsMixin"]


class CanvasToolsMixin:


    async def _execute_canvas_create(self, params: Dict) -> Dict:
            name = str(params.get("name") or "").strip()
            if not name:
                return {"success": False, "code": "invalid_params", "error": "缺少画布名称 (name)"}
            record = await self._canvas_call(
                "create_canvas",
                name=name,
                description=str(params.get("description") or ""),
                session_id=self._canvas_session_id(),
                actor="agent",
            )
            if self._is_canvas_error(record):
                return record
            return {
                "success": True,
                "canvas_id": record["id"],
                "version": record.get("version", 1),
                "message": "画布已创建并实时同步到前端画布页，后续操作请携带此 canvas_id",
            }


    async def _execute_canvas_read(self, params: Dict) -> Dict:
            canvas_id = str(params.get("canvas_id") or "").strip()
            if not canvas_id:
                return {"success": False, "code": "invalid_params", "error": "缺少 canvas_id"}
            record = await self._canvas_call("read_canvas", canvas_id=canvas_id)
            if self._is_canvas_error(record):
                return record
            return {
                "success": True,
                "canvas": record,
                "version": record.get("version"),
                "message": "后续修改操作可将此 version 作为 base_version 传入",
            }


    async def _execute_canvas_add_node(self, params: Dict) -> Dict:
            canvas_id = str(params.get("canvas_id") or "").strip()
            node_type = str(params.get("node_type") or "").strip()
            if not canvas_id or not node_type:
                return {
                    "success": False,
                    "code": "invalid_params",
                    "error": "缺少 canvas_id 或 node_type",
                }
            node = await self._canvas_call(
                "add_node",
                canvas_id=canvas_id,
                node_type=node_type,
                config=params.get("config") or None,
                position=params.get("position") or None,
                label=params.get("label") or None,
                base_version=params.get("base_version"),
                session_id=self._canvas_session_id(),
                actor="agent",
            )
            if self._is_canvas_error(node):
                return node
            return {"success": True, "node": node}


    async def _execute_canvas_connect(self, params: Dict) -> Dict:
            canvas_id = str(params.get("canvas_id") or "").strip()
            source_node = str(params.get("source_node") or "").strip()
            target_node = str(params.get("target_node") or "").strip()
            if not canvas_id or not source_node or not target_node:
                return {
                    "success": False,
                    "code": "invalid_params",
                    "error": "缺少 canvas_id / source_node / target_node",
                }
            edge = await self._canvas_call(
                "connect",
                canvas_id=canvas_id,
                source_node=source_node,
                target_node=target_node,
                source_port=params.get("source_port") or None,
                target_port=params.get("target_port") or None,
                base_version=params.get("base_version"),
                session_id=self._canvas_session_id(),
                actor="agent",
            )
            if self._is_canvas_error(edge):
                return edge
            return {"success": True, "edge": edge}


    async def _execute_canvas_set_config(self, params: Dict) -> Dict:
            canvas_id = str(params.get("canvas_id") or "").strip()
            node_id = str(params.get("node_id") or "").strip()
            values = params.get("values")
            if not canvas_id or not node_id:
                return {
                    "success": False,
                    "code": "invalid_params",
                    "error": "缺少 canvas_id 或 node_id",
                }
            if not isinstance(values, dict):
                return {
                    "success": False,
                    "code": "invalid_params",
                    "error": "values 必须是对象（键为节点表单字段 id）",
                }
            node = await self._canvas_call(
                "set_config",
                canvas_id=canvas_id,
                node_id=node_id,
                values=values,
                base_version=params.get("base_version"),
                session_id=self._canvas_session_id(),
                actor="agent",
            )
            if self._is_canvas_error(node):
                return node
            return {"success": True, "node": node}


    async def _execute_canvas_move_node(self, params: Dict) -> Dict:
            canvas_id = str(params.get("canvas_id") or "").strip()
            node_id = str(params.get("node_id") or "").strip()
            try:
                x = float(params.get("x"))
                y = float(params.get("y"))
            except (TypeError, ValueError):
                return {
                    "success": False,
                    "code": "invalid_params",
                    "error": "x / y 必须是数值坐标",
                }
            if not canvas_id or not node_id:
                return {
                    "success": False,
                    "code": "invalid_params",
                    "error": "缺少 canvas_id 或 node_id",
                }
            node = await self._canvas_call(
                "move_node",
                canvas_id=canvas_id,
                node_id=node_id,
                x=x,
                y=y,
                base_version=params.get("base_version"),
                session_id=self._canvas_session_id(),
                actor="agent",
            )
            if self._is_canvas_error(node):
                return node
            return {"success": True, "node": node}


    async def _execute_canvas_remove_node(self, params: Dict) -> Dict:
            canvas_id = str(params.get("canvas_id") or "").strip()
            node_id = str(params.get("node_id") or "").strip()
            if not canvas_id or not node_id:
                return {
                    "success": False,
                    "code": "invalid_params",
                    "error": "缺少 canvas_id 或 node_id",
                }
            result = await self._canvas_call(
                "remove_node",
                canvas_id=canvas_id,
                node_id=node_id,
                base_version=params.get("base_version"),
                session_id=self._canvas_session_id(),
                actor="agent",
            )
            if self._is_canvas_error(result):
                return result
            return {"success": True, **result}


    async def _execute_canvas_layout(self, params: Dict) -> Dict:
            canvas_id = str(params.get("canvas_id") or "").strip()
            if not canvas_id:
                return {"success": False, "code": "invalid_params", "error": "缺少 canvas_id"}
            positions = await self._canvas_call(
                "apply_layout",
                canvas_id=canvas_id,
                base_version=params.get("base_version"),
                session_id=self._canvas_session_id(),
                actor="agent",
            )
            if self._is_canvas_error(positions):
                return positions
            return {"success": True, "positions": positions}


    async def _execute_canvas_list_nodes(self, params: Dict) -> Dict:
            limit = params.get("limit") or 20
            try:
                limit = int(limit)
            except (TypeError, ValueError):
                limit = 20
            nodes = await self._canvas_call(
                "list_nodes",
                query=params.get("query") or None,
                category=params.get("category") or None,
                limit=limit,
            )
            if self._is_canvas_error(nodes):
                return nodes
            return {"success": True, "nodes": nodes, "count": len(nodes)}


    async def _execute_node_schema(self, params: Dict) -> Dict:
            node_type = str(params.get("node_type") or "").strip()
            if not node_type:
                return {"success": False, "code": "invalid_params", "error": "缺少 node_type"}
            nodes = await self._canvas_call("list_nodes", query=node_type, limit=20)
            if self._is_canvas_error(nodes):
                return nodes
            exact = next((item for item in nodes or [] if item.get("type") == node_type), None)
            if exact is None:
                return {
                    "success": False,
                    "code": "unknown_node_type",
                    "error": f"节点类型不存在: {node_type}",
                    "candidates": [item.get("type") for item in nodes or []][:10],
                }
            return {"success": True, "node": exact}


    async def _execute_canvas_run(self, params: Dict) -> Dict:
            """编译画布 → neurflow 同步执行 → 返回节点级结果摘要"""
            canvas_id = str(params.get("canvas_id") or "").strip()
            if not canvas_id:
                return {"success": False, "code": "invalid_params", "error": "缺少 canvas_id"}
            record = await self._canvas_call("read_canvas", canvas_id=canvas_id)
            if self._is_canvas_error(record):
                return record

            from neurova.collaboration.canvas_bridge import canvas_to_workflow

            try:
                workflow = canvas_to_workflow(record, name=record.get("name") or canvas_id)
            except ValueError as e:
                return {"success": False, "code": "invalid_canvas", "error": str(e)}

            inputs = params.get("inputs") or {}
            executor = get_workflow_executor()
            # 请求级身份替代硬编码 "agent"：画布内知识库节点引用用户级远程配置
            # （默认私有）时按属主校验；无身份回退 "agent"（隔离校验将如实拒绝）
            # agent_id 一并带进执行上下文：画布里的 agent 节点派生子 Agent 后，报告要
            # 归进**发起这次画布的 Agent** 的上下文池（§6-418 仍开②）——REST 那条执行链
            # 早就传了 agent_id，工具这条链漏传，`ResolutionContext.agent_id` 便恒为 None。
            canvas_user_id, canvas_agent_id = "agent", None
            try:
                identityUser, identityAgent = self._agent_identity()
                canvas_user_id = str(identityUser or "") or "agent"
                canvas_agent_id = str(identityAgent or "") or None
            except Exception:  # noqa: BLE001 - 身份解析失败不阻断画布执行
                canvas_user_id = "agent"
            try:
                instance = executor.create_instance(workflow, inputs=inputs, user_id=canvas_user_id)
                instance = await executor.execute(
                    workflow,
                    inputs=inputs,
                    user_id=canvas_user_id,
                    agent_id=canvas_agent_id,
                    session_id=self._canvas_session_id(),
                    instance=instance,
                )
            except Exception as e:  # noqa: BLE001 - 执行失败要转成 LLM 可读结构
                logger.exception("画布工作流执行失败: %s", canvas_id)
                return {"success": False, "code": "run_failed", "error": str(e)}

            status = getattr(instance.status, "value", instance.status)
            node_results = {}
            for nid, nr in (getattr(instance, "node_results", None) or {}).items():
                node_results[nid] = {
                    "status": getattr(nr.status, "value", nr.status),
                    "output": getattr(nr, "output", None),
                    "error": getattr(nr, "error", None),
                    "duration": getattr(nr, "duration", None),
                }
            status_str = str(status)
            return {
                "success": status_str in ("completed", "succeeded", "success"),
                "status": status_str,
                "outputs": getattr(instance, "outputs", None) or {},
                "error": getattr(instance, "error", None),
                "node_results": node_results,
                "duration": getattr(instance, "duration", None),
            }


    async def _execute_canvas_apply_batch(self, params: Dict) -> Dict:
        canvas_id = str(params.get("canvas_id") or "").strip()
        if not canvas_id:
            return {"success": False, "code": "invalid_params", "error": "缺少 canvas_id"}
        operations = params.get("operations")
        if not isinstance(operations, list) or not operations:
            return {
                "success": False,
                "code": "invalid_params",
                "error": "operations 必须是非空列表",
            }
        result = await self._canvas_call(
            "apply_batch",
            canvas_id=canvas_id,
            operations=operations,
            base_version=params.get("base_version"),
            session_id=self._canvas_session_id(),
            actor="agent",
        )
        if self._is_canvas_error(result):
            return result
        return {"success": True, **result}

    def _canvas_session_id(self) -> Optional[str]:
        return getattr(self._agent, "current_session_id", None)

    @staticmethod
    def _canvas_error_result(e: Exception) -> Dict:
        if isinstance(e, CanvasVersionConflict):
            return {
                "success": False,
                "code": "version_conflict",
                "current_version": getattr(e, "current_version", None),
                "error": (
                    f"{e} —— 画布已被其他编辑者更新，请先用 canvas_read "
                    f"重新读取最新快照，再基于新版本号重试操作"
                ),
            }
        if isinstance(e, CanvasOpError):
            return {"success": False, "code": e.code, "error": str(e)}
        return {"success": False, "code": "canvas_error", "error": str(e)}

    _CANVAS_WRITE_METHODS = frozenset(
        {
            "add_node",
            "connect",
            "set_config",
            "move_node",
            "remove_node",
            "remove_edge",
            "apply_layout",
            "apply_batch",
        }
    )

    async def _canvas_call(self, method: str, **kwargs) -> Dict:
        """调用 CanvasOpService；业务异常统一转为结构化错误 dict"""
        canvas_id = str(kwargs.get("canvas_id") or "")
        if method in self._CANVAS_WRITE_METHODS and canvas_id:
            self._journalCanvasUndo(canvas_id)
        try:
            import neurova.tool_executor as public_tool_executor
            import neurova.tool_layers.tool_executor_impl as implementation

            # 公共 façade 优先以保留迁移前语义；实现路径仅补兼容旧测试注入。
            implementationFactory = implementation.__dict__.get("get_canvas_op_service")
            publicFactory = public_tool_executor.__dict__.get("get_canvas_op_service")
            if publicFactory is not None and publicFactory is not get_canvas_op_service:
                service_factory = publicFactory
            elif implementationFactory is not None and implementationFactory is not get_canvas_op_service:
                service_factory = implementationFactory
            else:
                service_factory = get_canvas_op_service
            result = await getattr(service_factory(), method)(**kwargs)
        except (CanvasOpError, CanvasVersionConflict) as e:
            return self._canvas_error_result(e)
        if method == "create_canvas" and isinstance(result, dict) and result.get("id"):
            self._journalCanvasCreated(str(result["id"]))
        return result

    @staticmethod
    def _is_canvas_error(result: Any) -> bool:
        return isinstance(result, dict) and result.get("success") is False
