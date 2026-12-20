# -*- coding: utf-8 -*-
"""记忆操作 dry-run 与操作账本读面（HS-17）。

- POST /admission/dry-run：复用 memory_admission.decideMemoryWrite 预览写入动作，
  零状态变更、不返回/不存原文；
- POST /refresh/dry-run：常驻答案刷新只读计划（would_write/skip/rewrite_retracted）；
- GET  /operations：当前作用域操作账本明细与聚合（trap-first 风格字段，支持
  operation/outcome/limit 过滤）；非法 chat_scope/operation/outcome 返回 422。
"""

from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_default
from neurova.collaboration.memory_scope import isExplicitScope
from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
from neurova.interfaces.api_standard import APIError, success_response

from .base import _get_request_id, get_memory_manager, logger, router


def _dryRunScope(agent_id: Optional[str], chat_scope: str, user: Any) -> tuple:
    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    identity = user if isinstance(user, dict) else {}
    return normalizeScope((
        agent_id or "default",
        identity.get("neuser_id") or identity.get("user_id") or "default",
        identity.get("user_id") or identity.get("neuser_id") or "default",
        chat_scope or "direct",
    ))


class AdmissionDryRunRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=50000, description="待预览的写入内容")
    metadata: Optional[Dict[str, Any]] = Field(default=None, description="可选 metadata（不落库）")


@router.post("/admission/dry-run", summary="写入准入 dry-run 预览（只读、不落状态）")
async def admission_dry_run(
    body: AdmissionDryRunRequest,
    agent_id: Optional[str] = Query(default=None, description="Agent ID（缺省 default）"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """预览写入将发生的动作（allow/redact/pending/block）；不写库/不排队/不存原文。"""
    from neurova.cognitive_layers.memory_layer.operation_dry_run import (
        dryRunEnabled,
        previewWriteAdmission,
    )

    if not dryRunEnabled():
        raise HTTPException(status_code=503, detail="记忆 dry-run 已关闭")
    try:
        scope = _dryRunScope(agent_id, chat_scope, user)
        preview = previewWriteAdmission(
            body.content, origin="api.dry_run", scope=scope,
        )
        return success_response(
            data=preview,
            message=f"写入 dry-run 预览: {preview.get('action')}",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("写入 dry-run 预览失败: %s", e)
        raise HTTPException(status_code=500, detail=f"写入 dry-run 预览失败: {str(e)}") from e


@router.post("/refresh/dry-run", summary="常驻答案刷新 dry-run 预览（只读、不落状态）")
async def refresh_dry_run(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """预览常驻答案刷新计划；不写 standing_answers / 版本表 / 操作账本。"""
    from neurova.cognitive_layers.memory_layer.operation_dry_run import (
        dryRunEnabled,
        previewStandingRefresh,
    )

    if not dryRunEnabled():
        raise HTTPException(status_code=503, detail="记忆 dry-run 已关闭")
    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    try:
        manager = get_memory_manager(agent_id, user)
        preview = previewStandingRefresh(manager, chat_scope=chat_scope)
        return success_response(
            data=preview,
            message=f"刷新 dry-run 预览: would_write={len(preview.get('would_write') or [])}",
            request_id=_get_request_id(req),
        )
    except HTTPException:
        raise
    except APIError:
        raise
    except Exception as e:
        logger.exception("刷新 dry-run 预览失败: %s", e)
        raise HTTPException(status_code=500, detail=f"刷新 dry-run 预览失败: {str(e)}") from e


@router.get("/operations", summary="列出当前作用域的记忆操作账本（HS-17）")
async def list_memory_operations(
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = Query(default="direct", description="聊天作用域"),
    operation: Optional[str] = Query(default=None, description="按 operation 过滤"),
    outcome: Optional[str] = Query(default=None, description="按 outcome 过滤"),
    limit: int = Query(default=50, ge=1, le=200, description="返回条数上限"),
    req: Request = None,
    user: Dict[str, Any] = Depends(get_current_user_or_default),
):
    """按当前作用域读操作记录明细与聚合（不返回原文）。"""
    from neurova.cognitive_layers.memory_layer.memory_operation_log import (
        getMemoryOperationLogStore,
        validateOperation,
        validateOutcome,
    )

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    try:
        if operation:
            validateOperation(operation)
        if outcome:
            validateOutcome(outcome)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        scope = _dryRunScope(agent_id, chat_scope, user)
        store = getMemoryOperationLogStore()
        entries = store.listEntries(
            scope=scope, operation=operation, outcome=outcome, limit=limit,
        )
        summary = store.aggregate(scope=scope)
        return success_response(
            data={
                "summary": summary,
                "entries": entries,
                "count": len(entries),
            },
            message=f"共 {len(entries)} 条记忆操作记录",
            request_id=_get_request_id(req),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("记忆操作记录读取失败: %s", e)
        raise APIError.internal(f"记忆操作记录读取失败: {str(e)}") from e