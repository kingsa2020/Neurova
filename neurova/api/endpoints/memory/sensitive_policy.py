# -*- coding: utf-8 -*-
"""敏感写入作用域策略接口（HS-20）——作用域门读写与清空。

- GET/PUT/DELETE ``/sensitive-policy``（字面路由，须先于 ``crud`` 的
  ``/{memory_id}`` 注册）；
- 作用域由登录身份 + ``agent_id`` + ``chat_scope`` 推出的四元组构成（与
  ``/consolidation-policy`` 共用同一作用域门 helper）：用户只能读写自己身份下的作用域；
- 非法配置 400（``SensitivePolicyError`` 原文回传）；清空/空策略回退全局开关；
- 写/清落仓内审计单源（在 ``sensitive_policy`` 模块内完成）。
"""

from typing import Any, Dict, Optional

from fastapi import Body, Depends, HTTPException, Query, Request

from neurova.api.auth import get_current_user_or_default
from neurova.cognitive_layers.memory_layer.sensitive_policy import (
    SensitivePolicyError,
    clearSensitivePolicy,
    getSensitivePolicy,
    setSensitivePolicy,
)
from neurova.interfaces.api_standard import success_response

from .base import _get_request_id, logger, router
from .consolidation_policy import _actorOf, _policyScope


@router.get("/sensitive-policy", summary="读取作用域敏感写入策略")
async def get_scope_sensitive_policy(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """读取当前身份作用域的敏感写入策略（生效值 + 覆写 + 默认值 + 可用标签）。"""
    try:
        scope = _policyScope(agent_id, chat_scope, user)
        view = getSensitivePolicy(scope)
        return success_response(
            data=view,
            message="敏感写入策略读取成功",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("敏感写入策略读取失败: %s", e)
        raise HTTPException(status_code=500, detail=f"敏感写入策略读取失败: {str(e)}") from e


@router.put("/sensitive-policy", summary="写入作用域敏感写入策略")
async def put_scope_sensitive_policy(
    payload: Dict[str, Any] = Body(
        ..., description="sensitivePolicy（writeAction/excludedTags）",
    ),
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """写入/替换当前身份作用域策略；空对象清空覆写回退全局；非法配置 400。"""
    try:
        scope = _policyScope(agent_id, chat_scope, user)
        setSensitivePolicy(scope, payload, actor=_actorOf(user))
        view = getSensitivePolicy(scope)
        return success_response(
            data=view,
            message="敏感写入策略已更新",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except SensitivePolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("敏感写入策略写入失败: %s", e)
        raise HTTPException(status_code=500, detail=f"敏感写入策略写入失败: {str(e)}") from e


@router.delete("/sensitive-policy", summary="清空作用域敏感写入策略")
async def delete_scope_sensitive_policy(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """清空当前身份作用域策略覆写（回退全局开关与全量规则表）。"""
    try:
        scope = _policyScope(agent_id, chat_scope, user)
        clearSensitivePolicy(scope, actor=_actorOf(user))
        view = getSensitivePolicy(scope)
        return success_response(
            data=view,
            message="敏感写入策略已回退默认",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except SensitivePolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("敏感写入策略清空失败: %s", e)
        raise HTTPException(status_code=500, detail=f"敏感写入策略清空失败: {str(e)}") from e