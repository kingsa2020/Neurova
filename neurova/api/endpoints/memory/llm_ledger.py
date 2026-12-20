# -*- coding: utf-8 -*-
"""LLM 调用账本读面（HS-16）——GET /llm-ledger 与 /llm-ledger/entries。

作用域由 agent_id + 登录身份（neuser/user）+ chat_scope 推出；跨作用域不可见；
非法 chat_scope/group_by 返回 422；默认不返回 prompt/reply 原文。
"""

from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Query, Request

from neurova.api.auth import get_current_user_or_default
from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
from neurova.interfaces.api_standard import APIError, success_response

from .base import _get_request_id, logger, router


def _ledgerScope(agentId: Optional[str], chatScope: str, user: Dict[str, Any]):
    identity = user if isinstance(user, dict) else {}
    return normalizeScope((
        agentId or "default",
        identity.get("neuser_id") or identity.get("user_id") or "default",
        identity.get("user_id") or identity.get("neuser_id") or "default",
        chatScope or "direct",
    ))


@router.get("/llm-ledger", summary="按当前作用域聚合 LLM 调用账本（model/purpose/day）")
async def aggregate_llm_ledger(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    group_by: str = Query(default="model", description="聚合维度: model | purpose | day"),
    purpose: Optional[str] = Query(default=None, description="按 purpose 过滤"),
    model: Optional[str] = Query(default=None, description="按 model 过滤"),
    days: Optional[float] = Query(default=None, gt=0, description="仅统计最近 N 天"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """按当前身份作用域聚合 LLM 调用账本（metadata-only 默认口径）。"""
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        GROUP_BY_VALUES,
        getLlmRequestLedgerStore,
    )

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    if group_by not in GROUP_BY_VALUES:
        raise HTTPException(status_code=422, detail=f"非法 group_by: {group_by}")
    try:
        scope = _ledgerScope(agent_id, chat_scope, user)
        groups = getLlmRequestLedgerStore().aggregate(
            scope=scope, group_by=group_by, purpose=purpose, model=model, days=days,
        )
        return success_response(
            data={
                "group_by": group_by,
                "count": len(groups),
                "groups": groups,
                "total_calls": sum(int(g.get("calls") or 0) for g in groups),
                "total_tokens_in": sum(int(g.get("tokens_in") or 0) for g in groups),
                "total_tokens_out": sum(int(g.get("tokens_out") or 0) for g in groups),
                "total_failed": sum(int(g.get("failed_calls") or 0) for g in groups),
            },
            message=f"LLM 调用账本聚合 {len(groups)} 组",
            request_id=_get_request_id(req),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("LLM 调用账本聚合失败: %s", e)
        raise APIError.internal(f"LLM 调用账本聚合失败: {str(e)}") from e


@router.get("/llm-ledger/entries", summary="列出当前作用域的 LLM 调用账本明细")
async def list_llm_ledger_entries(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    purpose: Optional[str] = Query(default=None, description="按 purpose 过滤"),
    model: Optional[str] = Query(default=None, description="按 model 过滤"),
    days: Optional[float] = Query(default=None, gt=0, description="仅统计最近 N 天"),
    limit: int = Query(default=20, ge=1, le=200, description="返回条数"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """按当前身份作用域列出 LLM 调用账本明细（默认不返回 prompt/reply 原文）。"""
    from neurova.collaboration.memory_scope import isExplicitScope
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        getLlmRequestLedgerStore,
    )

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    try:
        scope = _ledgerScope(agent_id, chat_scope, user)
        entries = getLlmRequestLedgerStore().listEntries(
            scope=scope, limit=limit, purpose=purpose, model=model, days=days,
        )
        return success_response(
            data={"count": len(entries), "entries": entries},
            message=f"共 {len(entries)} 条 LLM 调用账本明细",
            request_id=_get_request_id(req),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("LLM 调用账本明细读取失败: %s", e)
        raise APIError.internal(f"LLM 调用账本明细读取失败: {str(e)}") from e
