# -*- coding: utf-8 -*-
"""巩固策略配置接口（HS-08）——作用域门读写与清空。

- GET/PUT/DELETE ``/consolidation-policy``（字面路由，须先于 ``crud`` 的
  ``/{memory_id}`` 注册）；
- 作用域由登录身份 + ``agent_id`` + ``chat_scope`` 推出的四元组构成：
  用户只能读写自己身份下的作用域（跨用户不可见、不可改）；
- 非法配置 400（``ConsolidationPolicyError`` 原文回传）；清空/空策略回退默认；
- 写/清落仓内审计单源（在 ``consolidation_policy`` 模块内完成）。
"""

from typing import Any, Dict, Optional

from fastapi import Body, Depends, HTTPException, Query, Request

from neurova.api.auth import get_current_user_or_default
from neurova.cognitive_layers.memory_layer.consolidation_policy import (
    ConsolidationPolicyError,
    clearConsolidationPolicy,
    getConsolidationPolicy,
    setConsolidationPolicy,
)
from neurova.interfaces.api_standard import success_response

from .base import _get_request_id, logger, router


def _policyScope(agent_id: Optional[str], chat_scope: str, user: Any) -> tuple:
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    identity = user if isinstance(user, dict) else {}
    neuserId = identity.get("neuser_id") or identity.get("user_id") or "default"
    userId = identity.get("user_id") or identity.get("neuser_id") or "default"
    return normalizeScope((
        agent_id or "default",
        neuserId,
        userId,
        chat_scope or "direct",
    ))


def _actorOf(user: Any) -> str:
    if isinstance(user, dict):
        return str(user.get("user_id") or user.get("username") or user.get("neuser_id") or "")
    return ""


@router.get("/consolidation-policy", summary="读取作用域巩固策略")
async def get_scope_consolidation_policy(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """读取当前身份作用域的巩固策略（生效值 + 覆写 + 默认值）。"""
    try:
        scope = _policyScope(agent_id, chat_scope, user)
        view = getConsolidationPolicy(scope)
        return success_response(
            data=view,
            message="巩固策略读取成功",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("巩固策略读取失败: %s", e)
        raise HTTPException(status_code=500, detail=f"巩固策略读取失败: {str(e)}") from e


@router.put("/consolidation-policy", summary="写入作用域巩固策略")
async def put_scope_consolidation_policy(
    payload: Dict[str, Any] = Body(..., description="consolidationPolicy（mission/maxSchemasPerCycle/maxCandidates/tokenBudget）"),
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """写入/替换当前身份作用域策略；空对象清空覆写回退默认；非法配置 400。"""
    try:
        scope = _policyScope(agent_id, chat_scope, user)
        setConsolidationPolicy(scope, payload, actor=_actorOf(user))
        view = getConsolidationPolicy(scope)
        return success_response(
            data=view,
            message="巩固策略已更新",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except ConsolidationPolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("巩固策略写入失败: %s", e)
        raise HTTPException(status_code=500, detail=f"巩固策略写入失败: {str(e)}") from e


@router.delete("/consolidation-policy", summary="清空作用域巩固策略")
async def delete_scope_consolidation_policy(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """清空当前身份作用域策略覆写（回退默认上限与无 mission）。"""
    try:
        scope = _policyScope(agent_id, chat_scope, user)
        clearConsolidationPolicy(scope, actor=_actorOf(user))
        view = getConsolidationPolicy(scope)
        return success_response(
            data=view,
            message="巩固策略已回退默认",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except ConsolidationPolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("巩固策略清空失败: %s", e)
        raise HTTPException(status_code=500, detail=f"巩固策略清空失败: {str(e)}") from e
