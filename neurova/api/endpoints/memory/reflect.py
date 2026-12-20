# -*- coding: utf-8 -*-
"""证据式反思问答端点（HS-14）——POST /api/v1/memory/reflect。

作用域由 agent_id + 登录身份（neuser/user）+ chat_scope 推出；跨作用域不可见；
非法 chat_scope 422；编造/外部/跨作用域引用返回 422 拒绝；开关
``NEUROVA_MEMORY_REFLECT=off`` 时返回 503；本端点是显式调用，不接 proactive_recall。
"""

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_default
from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
from neurova.interfaces.api_standard import APIError, success_response

from .base import _get_request_id, get_memory_manager, logger, router


class ReflectRequest(BaseModel):
    """证据式反思问答请求。"""

    question: str = Field(..., min_length=1, description="要基于证据回答的问题")
    based_on: Optional[List[str]] = Field(default=None, description="显式引用声明；必须全部在本轮检索集内")
    tags: Optional[List[str]] = Field(default=None, description="可选标签过滤")


def _get_memory_manager(agent_id: Optional[str], user: Dict[str, Any]):
    return get_memory_manager(agent_id, user)


def _reflectScope(agentId: Optional[str], chatScope: str, user: Dict[str, Any]):
    identity = user if isinstance(user, dict) else {}
    return normalizeScope((
        agentId or "default",
        identity.get("neuser_id") or identity.get("user_id") or "default",
        identity.get("user_id") or identity.get("neuser_id") or "default",
        chatScope or "direct",
    ))


@router.post("/reflect", summary="证据式反思问答（必先检索、引用校验、证据不足 abstain）")
async def reflect_memory(
    request: ReflectRequest = Body(...),
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """显式调用证据式反思问答；引用编造/未检索 id 一律 422 拒绝。"""
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.evidence_reflect import (
        REASON_DISABLED,
        STATUS_REJECTED,
        reflectEnabled,
        resolveReflectLlmFn,
        runEvidenceReflect,
    )

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    if not reflectEnabled():
        raise HTTPException(status_code=503, detail=f"记忆反思问答已关闭（{REASON_DISABLED}）")
    try:
        manager = _get_memory_manager(agent_id, user)
        scope = _reflectScope(agent_id, chat_scope, user)
        llm_fn = None
        try:
            from neurova.api.endpoints import get_agent_instance

            agent = get_agent_instance(agent_id or "")
            llm_fn = resolveReflectLlmFn(agent) if agent is not None else None
        except Exception as exc:  # noqa: BLE001 - agent 缺席/解析失败回落确定性证据拼接
            logger.debug("反思 LLM 回调解析跳过（走确定性证据拼接）: %s", exc)
        result = await asyncio.to_thread(
            runEvidenceReflect,
            manager,
            request.question,
            scope=scope,
            llm_fn=llm_fn,
            cited_ids=request.based_on,
            tags=request.tags,
        )
        if result.get("status") == STATUS_REJECTED:
            reason = str(result.get("reason") or "")
            if reason.startswith("invalid_citations") or reason == "invalid_scope":
                raise HTTPException(status_code=422, detail=reason)
        return success_response(
            data=result,
            message=f"证据式反思问答：{result.get('status')}",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except APIError:
        raise
    except Exception as e:
        logger.exception("证据式反思问答失败: %s", e)
        raise APIError.internal(f"证据式反思问答失败: {str(e)}") from e
