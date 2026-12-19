# -*- coding: utf-8 -*-
"""观察态读取接口（HS-05）——GET /{observation_id}/observation。

契约视图 + 版本历史摘要：
- 数据源：依赖图模块单例（与 /neuron 同一份）；版本历史复用既有
  ``memory_versions``（``versions._getVersionControl`` 的装配读取单点，不复制第二份）；
- 鉴权：沿用记忆面 router 级身份门；归属门由作用域推出（agent_id + 登录身份 +
  chat_scope），跨作用域/不存在一律 404，不泄露存在性；
- 版本组件未装配时不阻断读契约视图：``history_available=false`` 如实暴露。
"""

from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Query, Request

from neurova.api.auth import get_current_user_or_default
from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
from neurova.interfaces.api_standard import APIError, success_response

from .base import _get_request_id, logger, router
from .versions import _getVersionControl


@router.get("/{observation_id}/observation", summary="读取观察态契约视图与版本历史")
async def get_memory_observation(
    observation_id: str,
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    limit: int = Query(default=50, ge=1, le=200, description="版本历史条数上限"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """读取观察态（归纳/合并产物）的契约字段与版本历史。"""
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.dependency_graph import get_dependency_graph
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        getObservation,
        getObservationHistory,
    )

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    try:
        identity = user if isinstance(user, dict) else {}
        scope = normalizeScope((
            agent_id or "default",
            identity.get("neuser_id") or identity.get("user_id") or "default",
            identity.get("user_id") or identity.get("neuser_id") or "default",
            chat_scope or "direct",
        ))
        observation = getObservation(
            get_dependency_graph(), observation_id, scope=scope,
        )
        if observation is None:
            raise APIError.not_found(f"观察态不存在: {observation_id}")
        version_control = _getVersionControl(agent_id, required=False)
        history = (
            getObservationHistory(version_control, observation_id, scope=scope, limit=limit)
            if version_control is not None
            else []
        )
        return success_response(
            data={
                "observation_id": observation_id,
                "observation": observation,
                "history_available": version_control is not None,
                "count": len(history),
                "versions": history,
            },
            message=f"观察态 {observation_id}（{len(history)} 个版本）",
            request_id=_get_request_id(req),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("观察态读取失败: %s", e)
        raise APIError.internal(f"观察态读取失败: {str(e)}") from e
