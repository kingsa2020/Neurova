# -*- coding: utf-8 -*-
"""mobile WS 消息处理器（批次 5 Phase 9：七件事从 mobile_pairing.py 迁出）。

迁出模型列表/上下文面板/产物内容/代理切换/会话列表/会话创建与分发器。
WS 主循环仍在 `mobile_pairing.py`；门面再导出保持 `mp._handle_*` 历史调用
与测试 patch 缝不破。产物大小常量与分发器目标 handler 均经 `mobile_pairing`
模块惰性读取（`patch.object(mp, "_handle_session_list", ...)` 继续生效）。
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import List

from fastapi import HTTPException

from neurova.core.logger import get_logger

logger = get_logger(__name__)


async def _handle_model_list(ws, user_id: str) -> None:
    """模型候选列表（PC 切换模型数据源同源）：按 WS 用户 scope 取 provider 管理器。

    /v1/models 是 JWT 面（get_optional_user），移动 WS 凭证不可直调——经本代理
    消息类型在服务端直取 provider_manager，身份与 WS 会话同源。
    """
    modelsOut: List[dict] = []
    try:
        from neurova.llm.provider_manager import get_provider_manager_for_user

        manager = get_provider_manager_for_user({"user_id": user_id})
        allModels = manager.get_all_models() if hasattr(manager, "get_all_models") else []
        for model in allModels:
            modelsOut.append({
                "model_id": str(getattr(model, "id", "unknown")),
                "name": str(getattr(model, "name", "Unknown")),
                "provider": str(getattr(model, "owned_by", "") or ""),
                "context_window": getattr(model, "context_window", None),
                "connectable": bool((getattr(model, "metadata", None) or {}).get("connectable", False)),
                "is_active": bool(getattr(model, "is_active", False)),
            })
    except Exception as e:  # noqa: BLE001 — 列表失败诚实回空并记日志，不伪造候选
        logger.warning("mobile model:list 失败 user=%s: %s", user_id, e)
    if not modelsOut:
        # 与 console list_models 的默认项同语义：无候选时给 auto 兜底
        modelsOut = [{"model_id": "auto", "name": "Auto (自动选择)", "provider": "system",
                      "context_window": None, "connectable": True, "is_active": True}]
    try:
        await ws.send_json({"type": "model:list_result", "models": modelsOut})
    except Exception as e:  # noqa: BLE001 — 回帧失败多为连接已断，仍须留痕
        logger.warning("mobile model:list 回帧失败（连接可能已断）: %s", e)


async def _requireAgentAccess(ws, agent_id: str, user_id: str, action: str) -> bool:
    """移动 WS 面 Agent 属主门（C6/F-02）：越权回 agent_forbidden，不泄露内部细节。"""
    from neurova.api.agent_access import identityForUserId, requireAgentOwner

    try:
        requireAgentOwner(agent_id, identityForUserId(user_id), action=action)
        return True
    except HTTPException as denied:
        await ws.send_json({"type": "error", "code": "agent_forbidden",
                            "message": str(denied.detail)})
        return False


async def _handle_context_composition(ws, message: dict, user_id: str = "") -> None:
    """上下文面板数据（PC 悬停面板同源）：最近一轮实测 + 会话历史估算兜底。

    该 agent/会话尚无实测快照时 data=None + reason=no_data——前端按「暂无数据」
    处理，不伪造读数（与 HTTP 面 404 同口径）。
    """
    agentId = str(message.get("agent_id") or "default")
    sessionId = str(message.get("session_id") or "")
    if not await _requireAgentAccess(ws, agentId, user_id, action="查看上下文组成"):
        return
    if sessionId:
        try:
            from neurova.api.endpoints.console_session_views import _check_session_ownership
            from neurova.session_repository import get_session_repository

            target = get_session_repository().find_session(sessionId)
            if target is not None:
                _check_session_ownership(target, user_id)
        except HTTPException:
            await ws.send_json({"type": "error", "code": "session_forbidden",
                                "message": "会话不存在或无权访问"})
            return
        except Exception:  # noqa: BLE001 - 会话仓不可用时按无记录继续
            pass
    data = None
    reason = ""
    try:
        from neurova.context.composition import estimate_composition_from_history, get_last_composition

        comp = get_last_composition(agentId, sessionId or None)
        if comp is None and sessionId:
            comp = estimate_composition_from_history(agentId, sessionId)
        if comp is None:
            reason = "no_data"
        else:
            data = comp
    except Exception as e:  # noqa: BLE001
        logger.warning("mobile context:composition 失败 agent=%s: %s", agentId, e)
        reason = "query_failed"
    try:
        await ws.send_json({"type": "context:composition_result",
                            "data": data, "reason": reason})
    except Exception as e:  # noqa: BLE001 — 回帧失败多为连接已断，仍须留痕
        logger.warning("mobile context:composition 回帧失败（连接可能已断）: %s", e)


async def _handle_artifact_content(ws, message: dict, user_id: str) -> None:
    from neurova.api.endpoints import mobile_pairing as mobileModule

    """产出物内容取回：属主/共享校验与白名单路径解析与 HTTP 面同一事实源。

    _get_owned_artifact/_resolve_if_allowed 是 /v1/artifacts/{id}/content 的
    同一批函数（含 IDOR 404 口径），移动端不复刻第二套鉴权语义。
    """
    from neurova.api.endpoints import artifacts_api as artifactsMod

    artifactId = str(message.get("artifact_id") or "")
    try:
        info = artifactsMod._get_owned_artifact(artifactId, {"user_id": user_id})
        resolved = artifactsMod._resolve_if_allowed(Path(str(info.get("path", ""))))
        if not resolved.is_file():
            raise ValueError("产物文件不可用")
        raw = resolved.read_bytes()
        if len(raw) > mobileModule._ARTIFACT_WS_MAX_BYTES:
            await ws.send_json({"type": "error", "code": "artifact_too_large",
                                "message": f"产物超过移动端取回上限（{mobileModule._ARTIFACT_WS_MAX_BYTES} 字节），请在 PC 端查看"})
            return
        mime = str(info.get("mime_type") or "")
        kind = str(info.get("kind") or "")
        isText = mime.startswith("text/") or mime in ("application/json", "application/javascript") \
            or kind in ("markdown", "text", "code", "html")
        contentOut = raw.decode("utf-8", errors="replace") if isText \
            else base64.b64encode(raw).decode("ascii")
        await ws.send_json({"type": "artifact:content_result", "artifact_id": artifactId,
                            "name": info.get("name"), "kind": kind, "mime_type": mime,
                            "encoding": "utf8" if isText else "base64",
                            "content": contentOut})
    except HTTPException:
        await ws.send_json({"type": "error", "code": "artifact_not_found",
                            "message": "产物不存在或无权访问"})
    except ValueError as e:
        await ws.send_json({"type": "error", "code": "artifact_not_found",
                            "message": f"产物不可取回：{e}"})
    except Exception as e:  # noqa: BLE001 — 读盘/编码失败须留痕后如实回帧
        logger.error("mobile artifact:get 读内容失败 artifact=%s: %s", artifactId, e)
        await ws.send_json({"type": "error", "code": "artifact_read_failed",
                            "message": str(e)})


async def _handle_agent_switch(ws, data: dict, user_id: str = ""):
    """处理 agent:switch -- 切换 Agent（属主门：越权回 agent_forbidden）"""
    agent_id = data.get("agent_id", "")
    agent = None
    agentLookupFailed = False
    try:
        from neurova.api.endpoints import get_agent_instance

        agent = get_agent_instance(agent_id)
    except Exception:
        # 把故障读成"不存在"是 §6-126 那一族的又一形：装配/导入坏掉时客户端同样只收到
        # 一句 `agent_not_found`，服务端一行日志都没有——真因永远看不见。
        logger.exception("mobile 取 Agent 失败 agent=%s", agent_id)
        agentLookupFailed = True

    if agent is None:
        await ws.send_json({
            "type": "error",
            "code": "agent_lookup_failed" if agentLookupFailed else "agent_not_found",
            "message": (f"Agent '{agent_id}' 查询失败（详见服务端日志）" if agentLookupFailed
                        else f"Agent '{agent_id}' 不存在"),
        })
        return

    if agent_id and not await _requireAgentAccess(ws, agent_id, user_id, action="切换智能体"):
        return

    from neurova.agent.agent_identity import resolveAgentId

    await ws.send_json({
        "type": "agent:switched",
        "agent_id": agent_id,
        "config": {
            "agent_id": resolveAgentId(agent, agent_id),
            "name": getattr(agent, "name", agent_id),
        },
    })


async def _handle_session_list(ws, data: dict, user_id: str):
    """处理 session:list -- 列出会话

    审计修复 (P0-4): 原实现调 get_sessions(agent_id) 返回该 agent 下
    所有用户的完整会话（含全部消息），任何已配对手机可拉取全员对话。
    现按 WS 身份的 user_id 过滤, 且只返回摘要而非全文。
    """
    agent_id = data.get("agent_id", "default")
    if not await _requireAgentAccess(ws, agent_id, user_id, action="查看会话列表"):
        return
    try:
        from neurova.session_repository import get_session_repository as get_session_manager

        sm = get_session_manager()
        sessions = sm.list_sessions(agent_id=agent_id, user_id=user_id)
        await ws.send_json({"type": "session:list", "sessions": sessions})
    except Exception as e:
        logger.exception("mobile session:list 失败")
        await ws.send_json({"type": "error", "code": "session_list_failed", "message": str(e)})


async def _handle_session_create(ws, data: dict, user_id: str):
    """处理 session:create -- 创建新会话

    审计修复 (P0-4): 会话必须绑定创建者 user_id, 否则无归属。
    """
    agent_id = data.get("agent_id", "default")
    if not await _requireAgentAccess(ws, agent_id, user_id, action="创建会话"):
        return
    try:
        from neurova.session_repository import get_session_repository as get_session_manager

        sm = get_session_manager()
        session_id = sm.create_session(agent_id, user_id=user_id)
        await ws.send_json({"type": "session:created", "session": {"session_id": session_id, "agent_id": agent_id}})
    except Exception as e:
        logger.exception("mobile session:create 失败 agent=%s", agent_id)
        await ws.send_json({"type": "error", "code": "session_create_failed", "message": str(e)})


async def _handle_ws_message(ws, data: dict, user_id: str, pairing_id: str):
    from neurova.api.endpoints import mobile_pairing as mobileModule

    """WS 消息分发器

    任务4（台账第五节登记③，双路径归一）：chat:send/chat:cancel 由
    mobile_websocket 的 receive 循环统一拦截（B-6 在流 task 路径），
    分发器不再内联承载平行分支——两类消息唯一处理入口为连接循环。
    """
    msg_type = data.get("type", "")
    handlers = {
        "agent:switch": lambda: mobileModule._handle_agent_switch(ws, data, user_id),
        "session:list": lambda: mobileModule._handle_session_list(ws, data, user_id),
        "session:create": lambda: mobileModule._handle_session_create(ws, data, user_id),
    }
    handler = handlers.get(msg_type)
    if handler is None:
        await ws.send_json({"type": "error", "code": "unknown_type", "message": f"Unknown message type: {msg_type}"})
        return
    try:
        await handler()
    except Exception as e:
        logger.exception("mobile WS 分发器处理 %s 失败", msg_type)
        await ws.send_json({"type": "error", "code": "handler_error", "message": str(e)})
