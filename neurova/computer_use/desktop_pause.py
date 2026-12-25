# -*- coding: utf-8 -*-
"""桌面会话暂停位（C1-1，reference_ag 加固批）——人工暂停/接管的状态单源。

语义（产品核心）："暂停只停 Agent 控制、监看继续"——暂停位只挂在 agent 变更
动作的统一咽喉（actions._holdDesktopLane）上，观察类（screenshot/dom_snapshot/
wait）与 REST 手动面（owner=rest-manual）不查位：人随时可以看、随时可以动手。

租户/会话段：键 = (tenantId, sessionId)，tenantId 由接入点现取
（currentUserTenantId 单源）；跨租户不可见，跨会话只影响被点名的会话。

归属校验不在此层：pauseSession/resumeSession 是纯标志位，"谁有权暂停这个
会话"由 REST 层（C1-2 的 pause/takeover/release 端点，属主或同租户 admin）
校验后调用——模块层保持纯状态可测。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

_lock = threading.RLock()
_paused: Dict[tuple, Dict[str, Any]] = {}


def _invalidateSessionFrames(sessionKey: Optional[str]) -> None:
    """暂停属控制面事件：递增帧代次，旧观测帧整体失效（RA-1）。"""
    try:
        from neurova.computer_use import frame_registry

        frame_registry.bumpEpoch(sessionKey)
    except Exception:  # noqa: BLE001 - 帧代次失效失败不影响暂停位语义
        pass


def pauseSession(tenantId: str, sessionKey: str, ownerKey: str) -> bool:
    """置暂停位（幂等；已暂停时保留首次 owner，不覆盖他人标志）。"""
    key = (str(tenantId or ""), str(sessionKey or ""))
    if not key[1]:
        return False
    with _lock:
        if key not in _paused:
            _paused[key] = {"owner": str(ownerKey or ""), "at": time.time()}
    if key[1] != ALL_SESSIONS_KEY:
        _invalidateSessionFrames(key[1])
    return True


#: 租户全域暂停键（emergency stop）：只停 Agent 控制，观察类照常。
ALL_SESSIONS_KEY = "*"


def pauseAll(tenantId: str, ownerKey: str) -> bool:
    """租户全域紧急停止（admin 入口）；幂等，保留首次 owner。"""
    ok = pauseSession(tenantId, ALL_SESSIONS_KEY, ownerKey)
    _invalidateSessionFrames(None)
    return ok


def resumeAll(tenantId: str) -> bool:
    """解除租户全域紧急停止。"""
    return resumeSession(tenantId, ALL_SESSIONS_KEY)


def resumeSession(tenantId: str, sessionKey: str) -> bool:
    """清暂停位（存在返回 True；本来就没暂停返回 False）。"""
    key = (str(tenantId or ""), str(sessionKey or ""))
    with _lock:
        return _paused.pop(key, None) is not None


def checkPaused(tenantId: str, sessionKey: str) -> bool:
    """该会话是否被暂停（会话位或租户全域位；agent 桌面咽喉查位入口）。"""
    tenant = str(tenantId or "")
    with _lock:
        return (
            (tenant, str(sessionKey or "")) in _paused
            or (tenant, ALL_SESSIONS_KEY) in _paused
        )


def pausedOwner(tenantId: str, sessionKey: str) -> Optional[str]:
    """暂停发起者（会话位优先，其次租户全域位；未暂停返回 None）。"""
    tenant = str(tenantId or "")
    with _lock:
        entry = (
            _paused.get((tenant, str(sessionKey or "")))
            or _paused.get((tenant, ALL_SESSIONS_KEY))
        )
        return entry["owner"] if entry else None


def pausedDetail(tenantId: str, sessionKey: str) -> Optional[Dict[str, Any]]:
    """完整暂停态（owner/at + scope），供 REST 状态查询与前端面板。"""
    tenant = str(tenantId or "")
    with _lock:
        entry = _paused.get((tenant, str(sessionKey or "")))
        if entry:
            return {**dict(entry), "scope": "session"}
        entry = _paused.get((tenant, ALL_SESSIONS_KEY))
        if entry:
            return {**dict(entry), "scope": "tenant"}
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


def resetForTest() -> None:
    """测试隔离：清空全部暂停位（生产勿调）。"""
    with _lock:
        _paused.clear()


__all__ = [
    "ALL_SESSIONS_KEY",
    "pauseSession",
    "resumeSession",
    "pauseAll",
    "resumeAll",
    "checkPaused",
    "pausedOwner",
    "pausedDetail",
    "currentPaused",
    "currentPausedOwner",
    "resetForTest",
]
