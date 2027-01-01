# -*- coding: utf-8 -*-
"""桌面会话暂停位（C1-1，reference_ag 加固批）——人工暂停/接管的状态单源。

语义（产品核心）："暂停只停 Agent 控制、监看继续"——暂停位只挂在 agent 变更
动作的统一咽喉（actions._holdDesktopLane 与 tool_executor 暂停闸）上，观察类
（screenshot/dom_snapshot/wait）与 REST 手动面（owner=rest-manual）不查位：
人随时可以看、随时可以动手。

租户/会话段：键 = (tenantId, sessionId)，tenantId 由接入点现取
（currentUserTenantId 单源）；跨租户不可见，跨会话只影响被点名的会话。

§3.3-5 TTL：暂停位默认 PAUSE_DEFAULT_TTL_SECONDS=24h 自动过期（防长期运行
残留/遗忘的暂停永久卡死），可传 ttlSeconds 自定义，ttlSeconds<=0 表示不过期
（人工显式持久暂停）；过期条目在查位/读取时惰性清理。

归属校验不在此层：pauseSession/resumeSession 是纯标志位，"谁有权暂停这个
会话"由 REST 层（C1-2 的 pause/takeover/release 端点，属主或同租户 admin）
校验后调用——模块层保持纯状态可测。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

#: 默认暂停 TTL（秒；24h，避免遗忘的暂停永久占位；显式人工可传 0 持久）
PAUSE_DEFAULT_TTL_SECONDS = 24 * 3600.0

#: 租户全域暂停键（emergency stop）：只停 Agent 控制，观察类照常。
ALL_SESSIONS_KEY = "*"

_lock = threading.RLock()
_paused: Dict[tuple, Dict[str, Any]] = {}
_clockFn = time.time


def _now() -> float:
    return float(_clockFn())


def _purgeExpiredLocked(now: float) -> None:
    expired = [
        key for key, entry in _paused.items()
        if entry.get("expiresAt") is not None and now >= float(entry["expiresAt"])
    ]
    for key in expired:
        _paused.pop(key, None)


def _invalidateSessionFrames(sessionKey: Optional[str]) -> None:
    """暂停属控制面事件：递增帧代次，旧观测帧整体失效（RA-1）。"""
    try:
        from neurova.computer_use import frame_registry

        frame_registry.bumpEpoch(sessionKey)
    except Exception:  # noqa: BLE001 - 帧代次失效失败不影响暂停位语义
        pass


def pauseSession(
    tenantId: str, sessionKey: str, ownerKey: str,
    *, ttlSeconds: Optional[float] = None, cause: str = "",
    handoffReady: bool = False, localResumeRequired: bool = False,
) -> bool:
    """置暂停位（幂等；已暂停时保留首次 owner，不覆盖他人标志）。

    ttlSeconds=None 用默认 24h；<=0 表示不过期（显式持久暂停）。
    cause/handoffReady/localResumeRequired 记录物理接管等来源与 handoff 元数据。
    """
    key = (str(tenantId or ""), str(sessionKey or ""))
    if not key[1]:
        return False
    if ttlSeconds is None:
        ttl = PAUSE_DEFAULT_TTL_SECONDS
    else:
        try:
            ttl = float(ttlSeconds)
        except (TypeError, ValueError):
            ttl = PAUSE_DEFAULT_TTL_SECONDS
    now = _now()
    with _lock:
        _purgeExpiredLocked(now)
        if key not in _paused:
            _paused[key] = {
                "owner": str(ownerKey or ""),
                "at": now,
                "expiresAt": (now + ttl) if ttl > 0 else None,
                "cause": str(cause or "manual"),
                "handoff_ready": bool(handoffReady),
                "local_resume_required": bool(localResumeRequired),
            }
    if key[1] != ALL_SESSIONS_KEY:
        _invalidateSessionFrames(key[1])
    return True


def pauseAll(
    tenantId: str, ownerKey: str, *, ttlSeconds: Optional[float] = None
) -> bool:
    """租户全域紧急停止（admin 入口）；幂等，保留首次 owner。"""
    ok = pauseSession(
        tenantId, ALL_SESSIONS_KEY, ownerKey, ttlSeconds=ttlSeconds)
    _invalidateSessionFrames(None)
    return ok


def resumeAll(tenantId: str) -> bool:
    """解除租户全域紧急停止。"""
    return resumeSession(tenantId, ALL_SESSIONS_KEY)


def resumeSession(tenantId: str, sessionKey: str) -> bool:
    """清暂停位（存在返回 True；本来就没暂停返回 False）。"""
    key = (str(tenantId or ""), str(sessionKey or ""))
    with _lock:
        _purgeExpiredLocked(_now())
        return _paused.pop(key, None) is not None


def checkPaused(tenantId: str, sessionKey: str) -> bool:
    """该会话是否被暂停（会话位或租户全域位；agent 桌面咽喉查位入口）。"""
    tenant = str(tenantId or "")
    now = _now()
    with _lock:
        _purgeExpiredLocked(now)
        return (
            (tenant, str(sessionKey or "")) in _paused
            or (tenant, ALL_SESSIONS_KEY) in _paused
        )


def pausedOwner(tenantId: str, sessionKey: str) -> Optional[str]:
    """暂停发起者（会话位优先，其次租户全域位；未暂停返回 None）。"""
    tenant = str(tenantId or "")
    now = _now()
    with _lock:
        _purgeExpiredLocked(now)
        entry = (
            _paused.get((tenant, str(sessionKey or "")))
            or _paused.get((tenant, ALL_SESSIONS_KEY))
        )
        return entry["owner"] if entry else None


def pausedCause(tenantId: str, sessionKey: str) -> Optional[str]:
    """暂停来源（物理解管/人工等）；未暂停返回 None。"""
    tenant = str(tenantId or "")
    now = _now()
    with _lock:
        _purgeExpiredLocked(now)
        entry = (
            _paused.get((tenant, str(sessionKey or "")))
            or _paused.get((tenant, ALL_SESSIONS_KEY))
        )
        return str(entry.get("cause") or "manual") if entry else None


def pausedDetail(tenantId: str, sessionKey: str) -> Optional[Dict[str, Any]]:
    """完整暂停态（owner/at/expiresAt + scope），供 REST 状态查询与前端面板。"""
    tenant = str(tenantId or "")
    now = _now()
    with _lock:
        _purgeExpiredLocked(now)
        entry = _paused.get((tenant, str(sessionKey or "")))
        if entry:
            detail = {**dict(entry), "scope": "session"}
            expires = detail.get("expiresAt")
            detail["remaining_seconds"] = (
                max(0.0, round(float(expires) - now, 3))
                if expires is not None else -1.0
            )
            return detail
        entry = _paused.get((tenant, ALL_SESSIONS_KEY))
        if entry:
            detail = {**dict(entry), "scope": "tenant"}
            expires = detail.get("expiresAt")
            detail["remaining_seconds"] = (
                max(0.0, round(float(expires) - now, 3))
                if expires is not None else -1.0
            )
            return detail
        return None


def currentPaused() -> bool:
    """当前请求上下文（租户 + 轮会话）是否处于暂停位（RA-4 统一咽喉取数口）。

    快路径：全局无任何暂停位时直接返回 False，不解析租户/身份（零开销）。
    """
    with _lock:
        if not _paused:
            return False
    try:
        from neurova.auth.user_group_model import currentUserTenantId
        from neurova.core.turn_context import get_turn_session_id

        return checkPaused(
            str(currentUserTenantId() or ""), get_turn_session_id() or ""
        )
    except Exception:  # noqa: BLE001 - 上下文缺失按未暂停（不误伤）
        return False


def currentPausedOwner() -> Optional[str]:
    """当前请求上下文暂停发起者（未暂停/上下文缺失返回 None）。"""
    with _lock:
        if not _paused:
            return None
    try:
        from neurova.auth.user_group_model import currentUserTenantId
        from neurova.core.turn_context import get_turn_session_id

        return pausedOwner(
            str(currentUserTenantId() or ""), get_turn_session_id() or ""
        )
    except Exception:  # noqa: BLE001
        return None


def currentPausedCause() -> Optional[str]:
    """当前请求上下文暂停来源（未暂停/上下文缺失返回 None）。"""
    with _lock:
        if not _paused:
            return None
    try:
        from neurova.auth.user_group_model import currentUserTenantId
        from neurova.core.turn_context import get_turn_session_id

        return pausedCause(
            str(currentUserTenantId() or ""), get_turn_session_id() or ""
        )
    except Exception:  # noqa: BLE001
        return None


def resetForTest() -> None:
    """测试隔离：清空全部暂停位并恢复系统时钟（生产勿调）。"""
    global _clockFn
    with _lock:
        _paused.clear()
        _clockFn = time.time


def _setClockForTest(fn) -> None:
    """测试注入时钟（None=恢复系统时钟；生产勿调）。"""
    global _clockFn
    _clockFn = fn if fn is not None else time.time


__all__ = [
    "ALL_SESSIONS_KEY",
    "PAUSE_DEFAULT_TTL_SECONDS",
    "pauseSession",
    "resumeSession",
    "pauseAll",
    "resumeAll",
    "checkPaused",
    "pausedOwner",
    "pausedCause",
    "pausedDetail",
    "currentPaused",
    "currentPausedOwner",
    "currentPausedCause",
    "resetForTest",
]
