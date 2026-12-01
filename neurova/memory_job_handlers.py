# -*- coding: utf-8 -*-
"""记忆作业的持久 payload 执行器。"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import Any, Dict, Iterator

from neurova.core.identity_context import get_request_user_id, set_request_user_id
from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope


@contextmanager
def _requestScope(job: Dict[str, Any]) -> Iterator[None]:
    scope = tuple(job.get("scope") or ())
    if len(scope) != 4 or not all(scope):
        raise ValueError("记忆作业缺少完整落盘作用域")
    previousUser = get_request_user_id()
    previousChatScope = get_turn_chat_scope()
    set_request_user_id(str(scope[2]))
    set_turn_chat_scope(str(scope[3]))
    try:
        yield
    finally:
        set_request_user_id(previousUser)
        set_turn_chat_scope(previousChatScope)


def _consolidate(job: Dict[str, Any]) -> Dict[str, Any]:
    from neurova.api.endpoints import get_agent_instance

    scope = tuple(job["scope"])
    agent = get_agent_instance(str(scope[0]))
    tracker = getattr(agent, "idle_tracker", None)
    manager = getattr(agent, "memory_manager", None)
    if tracker is None or manager is None:
        raise RuntimeError(f"记忆巩固依赖尚未装配: agent={scope[0]}")
    with manager.request_scope(neuser_id=str(scope[1]), user_id=str(scope[2])):
        result = tracker.run_consolidation_cycle(
            job["payload"].get("phase") or "sleep", chat_scope=str(scope[3]),
        )
        tracker._last_consolidation_result = result
        return result or {}


def _import(job: Dict[str, Any]) -> Dict[str, Any]:
    from neurova.api.app import get_app_state
    from neurova.api.endpoints.memory_enhancement import _importMemoryBatch

    scope = tuple(job["scope"])
    state = get_app_state()
    agent = state.agents.get(str(scope[0])) if state is not None else None
    manager = getattr(agent, "memory_manager", None)
    if manager is None:
        raise RuntimeError(f"记忆导入依赖尚未装配: agent={scope[0]}")
    with manager.request_scope(neuser_id=str(scope[1]), user_id=str(scope[2])):
        return _importMemoryBatch(
            manager,
            job["payload"].get("memories") or [],
            job["payload"].get("merge_mode") or "append",
            job=job,
        )


def handleMemoryJobSync(job: Dict[str, Any]) -> Dict[str, Any]:
    kind = str(job.get("kind") or "")
    with _requestScope(job):
        if kind == "memory_consolidate":
            return _consolidate(job)
        if kind == "memory_import":
            return _import(job)
    raise ValueError(f"未知同步记忆作业类型: {kind}")


async def handleMemoryJob(job: Dict[str, Any]) -> Dict[str, Any]:
    kind = str(job.get("kind") or "")
    if kind != "memory_distill":
        return await asyncio.to_thread(handleMemoryJobSync, job)

    from neurova.api.endpoints import get_agent_instance
    from neurova.knowledge.document_pipeline import ParsedDocument
    from neurova.memory import distiller

    scope = tuple(job["scope"])
    payload = job["payload"]
    agent = get_agent_instance(str(scope[0]))
    if agent is None:
        raise RuntimeError(f"记忆蒸馏 Agent 尚未装配: agent={scope[0]}")
    with _requestScope(job):
        if payload.get("target") == "document":
            document = ParsedDocument(**payload["document"])
            return await distiller.distillDocumentMemory(
                agent, document, scope=scope, source_id=str(payload.get("source_id") or ""),
            )
        return await distiller.distillTurnMemory(
            agent,
            user_input=str(payload.get("user_input") or ""),
            reply=str(payload.get("reply") or ""),
            session_id=str(payload.get("session_id") or ""),
            scope=scope,
            memory_type=str(payload.get("memory_type") or "episodic"),
        )
