"""记忆待确认队列接口。

契约：
- GET    /v1/memory/pending                → 待审清单（登录用户看自己的提议；
                                             admin 看全部）
- POST   /v1/memory/pending/{id}/confirm   → 确认入主库（admin 或提议人）
- POST   /v1/memory/pending/{id}/reject    → 拒绝并记指纹防重提（admin 或提议人）
- GET    /v1/memory/pending/decisions      → 裁决历史（admin）

失败方向：队列独立于主记忆库——端点漏挂/前端漏接的后果是"待审项看不见"，
未确认记忆绝不会混进检索。
"""

from contextlib import contextmanager
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_default
from neurova.core.logger import get_logger
from neurova.interfaces.api_standard import (
    APIError,
    ErrorCodes,
    success_response,
)

from .base import _get_request_id, get_memory_manager, router

logger = get_logger(__name__)


class PendingDecisionRequest(BaseModel):
    note: str = Field(default="", description="裁决备注")
    # S16 人工审阅接通：敏感候选（sensitive_rule 非空）必须显式放行才可确认，
    # 缺省 False 时确认诚实报错（绝不静默放行）；拒收无需本字段。
    allow_sensitive: bool = Field(default=False, description="敏感候选显式放行")


def _get_store():
    from neurova.memory.pending_memory import get_pending_memory_store

    return get_pending_memory_store()


def _is_admin(user: Dict[str, Any]) -> bool:
    return str((user or {}).get("role") or "") == "admin"


def _validateChatScope(chat_scope: str) -> None:
    from neurova.collaboration.memory_scope import isExplicitScope

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")


def _recordScope(record: Dict[str, Any]) -> tuple:
    return tuple(str(record.get(key) or "") for key in (
        "scope_agent_id", "scope_neuser_id", "scope_user_id", "scope_chat_scope",
    ))


def _visibleToUser(record: Dict[str, Any], user: Dict[str, Any], agent_id: str, chat_scope: str) -> bool:
    scope = _recordScope(record)
    if not all(scope):
        return False
    expected = (
        str(agent_id or "default"),
        str(user.get("neuser_id") or user.get("tenant_id") or "default"),
        str(user.get("user_id") or "default"),
        chat_scope,
    )
    return scope == expected


def _authorizePendingRecord(
    record: Dict[str, Any], user: Dict[str, Any], agent_id: str, chat_scope: str,
) -> None:
    scope = _recordScope(record)
    if not all(scope) or scope[0] != str(agent_id or "default") or scope[3] != chat_scope:
        raise APIError(ErrorCodes.PERMISSION_DENIED, "待确认记录不在当前 Agent 或聊天作用域")
    if not _is_admin(user) and (
        record.get("proposed_by") != str(user.get("user_id") or "")
        or not _visibleToUser(record, user, agent_id, chat_scope)
    ):
        raise APIError(ErrorCodes.PERMISSION_DENIED, "仅提议人或管理员可操作")


@contextmanager
def _recordChatScope(scope: tuple):
    from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope

    previous = get_turn_chat_scope()
    set_turn_chat_scope(scope[3] if all(scope) else None)
    try:
        yield
    finally:
        set_turn_chat_scope(previous)


def _matchesAgentChat(record: Dict[str, Any], agent_id: str, chat_scope: str) -> bool:
    scope = _recordScope(record)
    return all(scope) and scope[0] == str(agent_id or "default") and scope[3] == chat_scope


@router.get("/pending", summary="待确认记忆清单")
async def list_pending_memories(
    user: Dict[str, Any] = Depends(get_current_user_or_default),
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = "direct",
):
    """登录用户看自己的提议；admin 看全部（字面路由，注册在 /{memory_id} 前）。"""
    _validateChatScope(chat_scope)
    try:
        store = _get_store()
        uid = str(user.get("user_id") or "")
        records = store.list_pending() if _is_admin(user) else [
            record for record in store.list_pending(proposed_by=uid)
            if _visibleToUser(record, user, agent_id or "default", chat_scope)
        ]
        if _is_admin(user):
            records = [
                record for record in records
                if _matchesAgentChat(record, agent_id or "default", chat_scope)
            ]
        return success_response(
            data={"items": records, "total": len(records)},
            request_id=_get_request_id(None),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("待确认记忆清单失败: %s", e)
        raise APIError(ErrorCodes.INTERNAL_ERROR, f"待确认记忆清单失败: {str(e)}") from e


@router.get("/pending/decisions", summary="待确认记忆裁决历史")
async def list_pending_decisions(
    status: str = Query(default="confirmed", description="confirmed / rejected"),
    user: Dict[str, Any] = Depends(get_current_user_or_default),
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = "direct",
):
    """裁决历史（仅 admin，按 Agent 与聊天作用域收窄）。"""
    if not _is_admin(user):
        raise APIError(ErrorCodes.PERMISSION_DENIED, "仅管理员可查看裁决历史")
    _validateChatScope(chat_scope)
    try:
        store = _get_store()
        records = [
            record for record in store.list_decisions(status=status)
            if _matchesAgentChat(record, agent_id or "default", chat_scope)
        ]
        return success_response(
            data={"items": records, "total": len(records)},
            request_id=_get_request_id(None),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("裁决历史查询失败: %s", e)
        raise APIError(ErrorCodes.INTERNAL_ERROR, f"裁决历史查询失败: {str(e)}") from e


@router.post("/pending/{pending_id}/confirm", summary="确认记忆入主库")
async def confirm_pending_memory(
    pending_id: str,
    body: PendingDecisionRequest = PendingDecisionRequest(),
    user: Dict[str, Any] = Depends(get_current_user_or_default),
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = "direct",
):
    """确认后经真实 remember 链路落库（admin 或提议人）。"""
    _validateChatScope(chat_scope)
    try:
        store = _get_store()
        rec = store.get(pending_id)
        if rec is None:
            raise APIError(ErrorCodes.NOT_FOUND, "待确认记录不存在")
        uid = str(user.get("user_id") or "")
        _authorizePendingRecord(rec, user, agent_id or "default", chat_scope)

        # 审计⑩：动作必须经 remember_fn 在 store.confirm 锁内执行——
        # 端点先执行后标记的旧顺序在"动作成功、标记失败"的窗口留下
        # 状态机缺口（store 重复确认 → 重复写库/要求拒绝已执行的提议）
        candidateScope = _recordScope(rec)
        managerUser = user
        managerAgentId = agent_id
        if any(candidateScope):
            managerAgentId = candidateScope[0]
            managerUser = {
                **user,
                "user_id": candidateScope[2],
                "neuser_id": candidateScope[1],
                "tenant_id": candidateScope[1],
            }
        manager = get_memory_manager(managerAgentId, managerUser)

        # 核验轮修复②：forget 提议按动作分流——确认=真删除目标记忆，
        # 绝不把遗忘摘要当新记忆写入主库
        if rec.get("proposed_action") == "forget":
            target = str(rec.get("target_memory_id") or "")
            if not target:
                raise APIError(ErrorCodes.MEMORY_OPERATION_FAILED, "forget 提议缺少目标记忆 ID")

            def _do_forget(_content: str, _category: str, _memory_type: str) -> str:
                # P1#11：遗忘前先读目标正文——删除成功后登记遗忘墓碑，
                # 防再提炼/重复提议把用户删掉的事实复活
                before = None
                try:
                    before = manager.get_memory(target, agent_wide=True)
                except Exception:  # noqa: BLE001 - 读不到正文不阻断遗忘
                    logger.debug("forget 墓碑前置读取正文失败: %s", target, exc_info=True)
                deleted = manager.forget(target, soft=True)
                if not deleted:
                    raise APIError(ErrorCodes.NOT_FOUND, "目标记忆不存在或已删除，请拒绝该提议")
                if before and str(before.get("content") or "").strip():
                    try:
                        store.tombstone_content(
                            str(before["content"]), by_user=uid, source="forget_proposal",
                            scope=candidateScope,
                        )
                    except Exception:  # noqa: BLE001 - 墓碑登记失败不回滚遗忘
                        logger.warning("遗忘墓碑登记失败: %s", target, exc_info=True)
                return target

            with _recordChatScope(candidateScope):
                out = store.confirm(pending_id, _do_forget, decided_by=uid)
            return success_response(
                data={"memory_id": out.get("memory_id"), "pending_id": pending_id, "action": "forget"},
                message="记忆已确认遗忘",
                request_id=_get_request_id(None),
            )

        def _do_remember(content: str, category: str, memory_type: str) -> str:
            # P1#11②：同归一化键的旧活跃记忆先软遗忘
            # （"同一事实的新说法"确定性接管，无 LLM）；覆盖失败不阻断入库。
            try:
                from neurova.memory.pending_memory import supersede_same_key

                superseded = supersede_same_key(manager, content)
                if superseded:
                    logger.info("normalized_key 覆盖旧记忆 %s（新说法接管）", superseded)
            except Exception:  # noqa: BLE001
                logger.debug("normalized_key 覆盖跳过", exc_info=True)
            meta = {
                "from_pending": True,
                "pending_id": pending_id,
                "chat_scope": candidateScope[3] if all(candidateScope) else "direct",
                "entities": rec.get("entities") or [],
            }
            recMeta = rec.get("metadata") if isinstance(rec.get("metadata"), dict) else {}
            meta.update(recMeta)
            newId = manager.remember(
                content=content,
                category=category,
                memory_type=memory_type,
                metadata=meta,
                occurred_at=rec.get("event_time") or None,
            )
            action = str(rec.get("proposed_action") or "store").strip().lower()
            mergedFrom = rec.get("merged_from") or []
            if action in ("merge", "update") and newId and mergedFrom:
                from neurova.memory.conflict_merge import supersedeMergedTargets

                done = supersedeMergedTargets(
                    manager, mergedFrom, str(newId), basis=f"llm_{action}",
                )
                logger.info("待审合并确认：新=%s 旧目标失效=%s", newId, done)
            return newId

        with _recordChatScope(candidateScope):
            out = store.confirm(
                pending_id,
                _do_remember,
                allow_sensitive=body.allow_sensitive,
                decided_by=uid,
            )
        return success_response(
            data={"memory_id": out.get("memory_id"), "pending_id": pending_id},
            message="记忆已确认入库",
            request_id=_get_request_id(None),
        )
    except APIError:
        raise
    except ValueError as e:
        # S16：敏感候选未显式放行等业务拒绝——诚实 4xx 带原因，不当 500 吞掉
        raise APIError(ErrorCodes.VALIDATION_ERROR, str(e)) from e
    except Exception as e:
        logger.exception("确认记忆失败: %s", e)
        raise APIError(ErrorCodes.MEMORY_OPERATION_FAILED, f"确认记忆失败: {str(e)}") from e


@router.post("/pending/{pending_id}/reject", summary="拒绝记忆提议")
async def reject_pending_memory(
    pending_id: str,
    body: PendingDecisionRequest = PendingDecisionRequest(),
    user: Dict[str, Any] = Depends(get_current_user_or_default),
    agent_id: Optional[str] = Query(default=None, description="Agent ID"),
    chat_scope: str = "direct",
):
    """拒绝并记指纹（同内容不再被重复提议；admin 或提议人）。"""
    _validateChatScope(chat_scope)
    try:
        store = _get_store()
        rec = store.get(pending_id)
        if rec is None:
            raise APIError(ErrorCodes.NOT_FOUND, "待确认记录不存在")
        uid = str(user.get("user_id") or "")
        _authorizePendingRecord(rec, user, agent_id or "default", chat_scope)

        store.reject(pending_id, rejected_by=uid, note=body.note)
        return success_response(
            data={"pending_id": pending_id, "status": "rejected"},
            message="已拒绝，同内容不再重复提议",
            request_id=_get_request_id(None),
        )
    except APIError:
        raise
    except Exception as e:
        logger.exception("拒绝记忆失败: %s", e)
        raise APIError(ErrorCodes.MEMORY_OPERATION_FAILED, f"拒绝记忆失败: {str(e)}") from e
