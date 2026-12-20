# -*- coding: utf-8 -*-
"""检索 trace 读面（HS-03）——GET /recall-traces 与 /recall-traces/{trace_id}。

作用域由 agent_id + 登录身份（neuser/user）+ chat_scope 推出（与观察态读面同口径），
跨作用域/不存在一律 404（不泄露存在性）；非法 chat_scope 422。
"""

from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Query, Request

from neurova.api.auth import get_current_user_or_default
from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
from neurova.interfaces.api_standard import APIError, success_response

from .base import _get_request_id, logger, router


def _traceScope(agentId: Optional[str], chatScope: str, user: Dict[str, Any]):
    identity = user if isinstance(user, dict) else {}
    return normalizeScope((
        agentId or "default",
        identity.get("neuser_id") or identity.get("user_id") or "default",
        identity.get("user_id") or identity.get("neuser_id") or "default",
        chatScope or "direct",
    ))


@router.get("/recall-traces", summary="列出当前作用域的检索 trace")
async def list_recall_traces(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    limit: int = Query(default=20, ge=1, le=100, description="返回条数"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """按当前身份作用域列最近检索 trace（metadata-only）。"""
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.recall_trace_store import getRecallTraceStore

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    try:
        scope = _traceScope(agent_id, chat_scope, user)
        rows = getRecallTraceStore().list(scope=scope, limit=limit)
        return success_response(
            data={"count": len(rows), "traces": rows},
            message=f"共 {len(rows)} 条检索 trace",
            request_id=_get_request_id(req),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("检索 trace 列表读取失败: %s", e)
        raise APIError.internal(f"检索 trace 列表读取失败: {str(e)}") from e


@router.get("/recall-traces/{trace_id}", summary="读取单条检索 trace")
async def get_recall_trace(
    trace_id: str,
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """读取当前作用域的一条检索 trace 契约视图。"""
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.recall_trace_store import getRecallTraceStore

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    try:
        scope = _traceScope(agent_id, chat_scope, user)
        item = getRecallTraceStore().get(trace_id, scope=scope)
        if item is None:
            raise APIError.not_found(f"检索 trace 不存在: {trace_id}")
        return success_response(
            data=item,
            message=f"检索 trace {trace_id}",
            request_id=_get_request_id(req),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("检索 trace 读取失败: %s", e)
        raise APIError.internal(f"检索 trace 读取失败: {str(e)}") from e
