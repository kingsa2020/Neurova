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


def pauseSession(tenantId: str, sessionKey: str, ownerKey: str) -> bool:
    """置暂停位（幂等；已暂停时保留首次 owner，不覆盖他人标志）。"""
    key = (str(tenantId or ""), str(sessionKey or ""))
    if not key[1]:
        return False
    with _lock:
        if key in _paused:
            return True
        _paused[key] = {"owner": str(ownerKey or ""), "at": time.time()}
        return True


def resumeSession(tenantId: str, sessionKey: str) -> bool:
    """清暂停位（存在返回 True；本来就没暂停返回 False）。"""
    key = (str(tenantId or ""), str(sessionKey or ""))
    with _lock:
        return _paused.pop(key, None) is not None


def checkPaused(tenantId: str, sessionKey: str) -> bool:
    """该会话是否被暂停（agent 桌面咽喉查位入口）。"""
    with _lock:
        return (str(tenantId or ""), str(sessionKey or "")) in _paused


def pausedOwner(tenantId: str, sessionKey: str) -> Optional[str]:
    """暂停发起者（诊断/审计面用；未暂停返回 None）。"""
    with _lock:
        entry = _paused.get((str(tenantId or ""), str(sessionKey or "")))
        return entry["owner"] if entry else None


def pausedDetail(tenantId: str, sessionKey: str) -> Optional[Dict[str, Any]]:
    """完整暂停态（owner/at），供 REST 状态查询与前端面板。"""
    with _lock:
        entry = _paused.get((str(tenantId or ""), str(sessionKey or "")))
        return dict(entry) if entry else None


def resetForTest() -> None:
    """测试隔离：清空全部暂停位（生产勿调）。"""
    with _lock:
        _paused.clear()


__all__ = [
    "pauseSession",
    "resumeSession",
    "checkPaused",
    "pausedOwner",
    "pausedDetail",
    "resetForTest",
]
