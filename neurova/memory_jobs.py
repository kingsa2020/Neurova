# -*- coding: utf-8 -*-
"""记忆后台作业入口：复用进化作业表，不维护第二套队列。"""
from __future__ import annotations

import inspect
import threading
import uuid
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from neurova.evolution.job_queue import get_evolution_job_queue

MemoryScope = Tuple[str, str, str, str]
MEMORY_JOB_KINDS = (
    "memory_distill",
    "memory_consolidate",
    "memory_import",
)

_handlers: Dict[Tuple[str, MemoryScope], Callable[[Dict[str, Any]], Any]] = {}
_handlersLock = threading.RLock()


def normalizeMemoryScope(scope: MemoryScope) -> MemoryScope:
    values = tuple(str(value or "") for value in scope)
    if len(values) != 4 or not all(values):
        raise ValueError("记忆作业作用域必须为 agent/neuser/user/chat_scope 四元组")
    return values  # type: ignore[return-value]


def enqueueMemoryJob(
    kind: str,
    payload: Dict[str, Any],
    scope: MemoryScope,
    *,
    idempotencyKey: Optional[str] = None,
) -> Dict[str, Any]:
    if kind not in MEMORY_JOB_KINDS:
        raise ValueError(f"未知记忆作业类型: {kind}")
    normalizedScope = normalizeMemoryScope(scope)
    scopedKey = "\0".join((kind, *normalizedScope, idempotencyKey or uuid.uuid4().hex))
    return get_evolution_job_queue().enqueue(
        kind,
        payload,
        scopedKey,
        scope=normalizedScope,
    )


def getMemoryJob(jobId: str) -> Optional[Dict[str, Any]]:
    return get_evolution_job_queue().get(jobId)


async def waitForMemoryJob(
    jobId: str, *, timeout: float = 30.0, pollInterval: float = 0.05,
) -> Optional[Dict[str, Any]]:
    import asyncio
    import time

    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        record = getMemoryJob(jobId)
        if record is None or record["status"] in ("done", "failed"):
            return record
        if time.monotonic() >= deadline:
            return record
        await asyncio.sleep(max(0.01, float(pollInterval)))


def recoverMemoryJobs() -> int:
    recovered = 0
    for kind in MEMORY_JOB_KINDS:
        recovered += get_evolution_job_queue().recover_inflight(kind=kind)
    return recovered


def drainMemoryJobs(
    handler: Callable[[Dict[str, Any]], Any],
    *,
    scope: Optional[MemoryScope] = None,
    maxJobs: int = 5,
) -> int:
    processed = 0
    normalizedScope = normalizeMemoryScope(scope) if scope is not None else None
    queue = get_evolution_job_queue()
    for kind in MEMORY_JOB_KINDS:
        scopes = [normalizedScope] if normalizedScope is not None else queue.pendingScopes(kind=kind)
        for jobScope in scopes:
            processed += queue.drain(
                "memory-worker",
                handler,
                max_jobs=maxJobs,
                scope=jobScope,
                kind=kind,
                recover=False,
            )
    return processed


async def drainMemoryJobsAsync(
    handler: Callable[[Dict[str, Any]], Awaitable[Any]],
    *,
    scope: Optional[MemoryScope] = None,
    maxJobs: int = 5,
) -> int:
    processed = 0
    normalizedScope = normalizeMemoryScope(scope) if scope is not None else None
    queue = get_evolution_job_queue()
    for kind in MEMORY_JOB_KINDS:
        scopes = [normalizedScope] if normalizedScope is not None else queue.pendingScopes(kind=kind)
        for jobScope in scopes:
            processed += await queue.drainAsync(
                "memory-worker",
                handler,
                max_jobs=maxJobs,
                scope=jobScope,
                kind=kind,
                recover=False,
            )
    return processed


def registerMemoryJobHandler(
    kind: str,
    scope: MemoryScope,
    handler: Callable[[Dict[str, Any]], Any],
) -> None:
    if kind not in MEMORY_JOB_KINDS:
        raise ValueError(f"未知记忆作业类型: {kind}")
    with _handlersLock:
        _handlers[(kind, normalizeMemoryScope(scope))] = handler


def resetMemoryJobHandlers() -> None:
    with _handlersLock:
        _handlers.clear()


def _registeredHandler(job: Dict[str, Any]) -> Optional[Callable[[Dict[str, Any]], Any]]:
    scope = normalizeMemoryScope(tuple(job.get("scope") or ()))
    with _handlersLock:
        return _handlers.get((str(job.get("kind") or ""), scope))


async def handleMemoryJob(job: Dict[str, Any]) -> Dict[str, Any]:
    handler = _registeredHandler(job)
    if handler is None:
        from neurova.memory_job_handlers import handleMemoryJob as defaultHandler

        handler = defaultHandler
    result = handler(job)
    return await result if inspect.isawaitable(result) else result


def handleMemoryJobSync(job: Dict[str, Any]) -> Dict[str, Any]:
    handler = _registeredHandler(job)
    if handler is None:
        from neurova.memory_job_handlers import handleMemoryJobSync as defaultHandler

        handler = defaultHandler
    result = handler(job)
    if inspect.isawaitable(result):
        raise RuntimeError("同步记忆 worker 不能执行异步 handler")
    return result


async def runMemoryJobWorker(pollInterval: float = 1.0) -> None:
    import asyncio

    from neurova.core.logger import get_logger

    logger = get_logger(__name__)
    recovered = recoverMemoryJobs()
    if recovered:
        logger.info("记忆后台作业启动恢复 %d 条 in-flight", recovered)
    while True:
        try:
            await drainMemoryJobsAsync(handleMemoryJob, maxJobs=10)
        except Exception as exc:  # noqa: BLE001 - 队列故障退避，循环不退出
            logger.warning("记忆后台作业排水异常（退避）: %s", exc)
        await asyncio.sleep(max(0.2, float(pollInterval)))
