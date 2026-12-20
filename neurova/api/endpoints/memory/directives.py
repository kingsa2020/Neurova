# -*- coding: utf-8 -*-
"""指令/使命硬规则读写面（HS-15）——GET/PUT /directives。

作用域由 agent_id + 登录身份（neuser/user）+ chat_scope 推出；跨作用域隔离；
非法 chat_scope 422；PUT 全量覆盖（传空列表与空 mission 即清配置回退）。
"""

from typing import Any, Dict, List, Optional

from fastapi import Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_default
from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
from neurova.interfaces.api_standard import APIError, success_response

from .base import _get_request_id, get_memory_manager, logger, router


class UpdateDirectivesRequest(BaseModel):
    """更新指令/使命请求（全量覆盖当前作用域配置；传空即清配置回退）。"""

    directives: List[Any] = Field(default_factory=list, description="硬规则列表（字符串或 {text,tags,priority,enabled}）")
    mission: Optional[str] = Field(default="", description="使命描述（空串清空）")


def _get_memory_manager(agent_id: Optional[str], user: Dict[str, Any]):
    return get_memory_manager(agent_id, user)


def _directivesScope(agentId: Optional[str], chatScope: str, user: Dict[str, Any]):
    identity = user if isinstance(user, dict) else {}
    return normalizeScope((
        agentId or "default",
        identity.get("neuser_id") or identity.get("user_id") or "default",
        identity.get("user_id") or identity.get("neuser_id") or "default",
        chatScope or "direct",
    ))


@router.get("/directives", summary="读取当前作用域生效的硬性指令与使命")
async def get_directives(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    tags: Optional[str] = Query(default=None, description="按逗号分隔的请求 tags 过滤生效规则"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """读取当前身份作用域生效的 directives/mission 与冲突报告。"""
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.directives_mission import (
        resolveDirectivesForTurn,
    )

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    try:
        manager = _get_memory_manager(agent_id, user)
        scope = _directivesScope(agent_id, chat_scope, user)
        tagList = [t.strip() for t in str(tags or "").split(",") if t.strip()]
        resolved = resolveDirectivesForTurn(manager, scope=scope, tags=tagList or None)
        return success_response(
            data={
                "directives": resolved["directives"],
                "mission": resolved["mission"],
                "conflicts": resolved["conflicts"],
                "count": len(resolved["directives"]),
            },
            message=f"当前作用域生效硬规则 {len(resolved['directives'])} 条",
            request_id=_get_request_id(req),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("读取指令/使命失败: %s", e)
        raise APIError.internal(f"读取指令/使命失败: {str(e)}") from e


@router.put("/directives", summary="全量更新当前作用域的硬性指令与使命")
async def put_directives(
    request: UpdateDirectivesRequest = Body(...),
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """全量覆盖当前身份作用域的 directives 与 mission（写审计脱敏；空配置即回退）。"""
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.directives_mission import (
        setDirectivesForScope,
    )

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    try:
        manager = _get_memory_manager(agent_id, user)
        scope = _directivesScope(agent_id, chat_scope, user)
        identity = user if isinstance(user, dict) else {}
        operator = str(identity.get("user_id") or identity.get("neuser_id") or "system")
        result = setDirectivesForScope(
            manager,
            scope=scope,
            directives=request.directives or [],
            mission=request.mission or "",
            operator=operator,
        )
        return success_response(
            data=result,
            message=f"指令/使命已更新（{result.get('written', 0)} 条）",
            request_id=_get_request_id(req),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("更新指令/使命失败: %s", e)
        raise APIError.internal(f"更新指令/使命失败: {str(e)}") from e
