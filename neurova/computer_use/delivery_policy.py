# -*- coding: utf-8 -*-
"""投递策略（J3）——后台优先、前台需授权、用户在场让位。

状态机（每 (tenant, session) 一份授权位；在场探测是全局物理事实）：

- 观察类：不在本模块裁决（永远允许）。
- 后台路线（UIA/PostMessage）：不经过前台检查（用户在用也可后台操作）。
- 前台路线：用户空闲 >= 阈值 → 放行；用户在场 → 拒绝 user_control；
  显式 foreground grant（TTL）→ 即使在场也放行；探测未知 → 要求授权
  （fail-closed 只落在"抢真实输入"这一侧）。
- NEUROVA_CU_USER_PRESENCE=off：回滚旧的全局输入行为（忽略在场/授权）。

本模块只做裁决，不投递、不暂停、不写桌面；租户/会话键由调用点注入。
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

from neurova.computer_use import user_activity

__all__ = [
    "IDLE_ENV",
    "PRESENCE_ENV",
    "DEFAULT_IDLE_SECONDS",
    "presenceEnabled",
    "userPresenceEnabled",
    "idleTimeoutSeconds",
    "grantForeground",
    "revokeForeground",
    "foregroundGrantRemaining",
    "checkForeground",
    "fastTargetPresenceEnabled",
    "checkForegroundForTarget",
    "status",
    "resetForTest",
]

IDLE_ENV = "NEUROVA_CU_USER_IDLE_SECONDS"
PRESENCE_ENV = "NEUROVA_CU_USER_PRESENCE"
DEFAULT_IDLE_SECONDS = 10.0

_LOCK = threading.RLock()
_GRANTS: Dict[Tuple[str, str], Dict[str, Any]] = {}
_CLOCK = time.monotonic


def _key(tenantId: Any, sessionKey: Any) -> Tuple[str, str]:
    return (str(tenantId or ""), str(sessionKey or ""))


def presenceEnabled() -> bool:
    """在场让位总闸（单一事实源）：§3.3-6 统一慢模/快模目标让位默认值。

    默认 **off**（不改变存量 foreground 行为，能力优先）；显式
    NEUROVA_CU_USER_PRESENCE ∈ {1,true,yes,on} 才启用。
    """
    raw = os.environ.get(PRESENCE_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def userPresenceEnabled() -> bool:
    """慢模前台输入在场让位开关（与 fastTargetPresenceEnabled 同源）。"""
    return presenceEnabled()


def idleTimeoutSeconds() -> float:
    raw = os.environ.get(IDLE_ENV, "").strip()
    if not raw:
        return DEFAULT_IDLE_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_IDLE_SECONDS
    return value if value > 0 else DEFAULT_IDLE_SECONDS


def grantForeground(
    tenantId: str,
    sessionKey: str,
    ttlSeconds: float = 600.0,
    owner: str = "",
) -> Dict[str, Any]:
    """授予该会话前台输入许可（TTL 秒；显式 REST/admin 写入）。"""
    key = _key(tenantId, sessionKey)
    if not key[1]:
        return {"granted": False, "error": "缺少 session_id"}
    try:
        ttl = float(ttlSeconds)
    except (TypeError, ValueError):
        ttl = 600.0
    ttl = max(1.0, min(ttl, 86_400.0))
    expires = _CLOCK() + ttl
    with _LOCK:
        _GRANTS[key] = {"owner": str(owner or ""), "expires": expires, "ttl": ttl}
    return {"granted": True, "ttl_seconds": ttl, "expires_in_seconds": ttl}


def revokeForeground(tenantId: str, sessionKey: str) -> bool:
    with _LOCK:
        return _GRANTS.pop(_key(tenantId, sessionKey), None) is not None


def foregroundGrantRemaining(tenantId: str, sessionKey: str) -> float:
    key = _key(tenantId, sessionKey)
    now = _CLOCK()
    with _LOCK:
        entry = _GRANTS.get(key)
        if entry is None:
            return 0.0
        remaining = float(entry.get("expires") or 0.0) - now
        if remaining <= 0:
            _GRANTS.pop(key, None)
            return 0.0
        return round(remaining, 3)


def fastTargetPresenceEnabled() -> bool:
    """快模目标窗口感知在场让位：与 userPresenceEnabled 同一开关/默认（off）。"""
    return presenceEnabled()


_UNSET = object()


def checkForegroundForTarget(
    tenantId: str,
    sessionKey: str,
    *,
    targetWindowTitle: Optional[str] = None,
    idleSeconds: Optional[float] = None,
    foregroundTitle: Any = _UNSET,
) -> Dict[str, Any]:
    """目标窗口感知的自动在场判定（快模逐步检查用；慢模默认行为不变）。

    仅当用户输入发生在**目标窗口/目标前台**时让位（user_control）；
    后台其他应用的活动不打断（user_active_background）；空闲/离开目标窗口后
    下一步自动恢复；目标/前台未知时不暂停（不臆造让位，靠 Stop/cancel/租约兜底）。
    """
    if not fastTargetPresenceEnabled():
        return {"allowed": True, "reason": "presence_disabled", "code": ""}
    remaining = foregroundGrantRemaining(tenantId, sessionKey)
    if remaining > 0:
        return {"allowed": True, "reason": "grant", "code": "",
                "grant_remaining_seconds": remaining}
    age = (
        user_activity.lastInputAgeSeconds()
        if idleSeconds is None
        else float(idleSeconds)
    )
    timeout = idleTimeoutSeconds()
    if age is None:
        return {"allowed": True, "reason": "unknown_activity", "code": "",
                "idle_seconds": None}
    if float(age) >= timeout:
        return {"allowed": True, "reason": "idle", "code": "",
                "idle_seconds": float(age), "idle_timeout_seconds": timeout}
    fg = (
        user_activity.foregroundWindowTitle()
        if foregroundTitle is _UNSET
        else foregroundTitle
    )
    target = str(targetWindowTitle or "").strip().lower()
    fgText = str(fg or "").strip().lower()
    if not target or not fgText:
        return {"allowed": True, "reason": "unknown_target", "code": "",
                "idle_seconds": float(age)}
    if target in fgText or fgText in target:
        return {
            "allowed": False,
            "code": "user_control",
            "reason": "用户正在操作目标窗口（自动让位；离开/空闲后自动恢复）",
            "idle_seconds": float(age),
            "target_window": str(targetWindowTitle or ""),
            "foreground_title": str(fg or ""),
        }
    return {"allowed": True, "reason": "user_active_background", "code": "",
            "idle_seconds": float(age), "foreground_title": str(fg or "")}


def checkForeground(
    tenantId: str,
    sessionKey: str,
    *,
    idleSeconds: Optional[float] = None,
) -> Dict[str, Any]:
    """前台输入裁决：allowed/code/reason/idle_seconds。"""
    if not userPresenceEnabled():
        return {"allowed": True, "reason": "presence_disabled", "code": "",
                "idle_seconds": idleSeconds}
    remaining = foregroundGrantRemaining(tenantId, sessionKey)
    if remaining > 0:
        return {"allowed": True, "reason": "grant", "code": "",
                "grant_remaining_seconds": remaining}
    age = (
        user_activity.lastInputAgeSeconds()
        if idleSeconds is None
        else float(idleSeconds)
    )
    timeout = idleTimeoutSeconds()
    if age is None:
        return {
            "allowed": False,
            "code": "permission_required",
            "reason": "无法探测用户活动；前台输入需显式 foreground grant",
            "idle_seconds": None,
        }
    if float(age) >= timeout:
        return {"allowed": True, "reason": "idle", "code": "",
                "idle_seconds": float(age), "idle_timeout_seconds": timeout}
    return {
        "allowed": False,
        "code": "user_control",
        "reason": f"用户正在操作（idle={float(age):.1f}s < {timeout:.1f}s）；"
                  "后台路线可用，前台需等待空闲或显式授权",
        "idle_seconds": float(age),
        "idle_timeout_seconds": timeout,
    }


def status(
    tenantId: str,
    sessionKey: str,
    *,
    idleSeconds: Optional[float] = None,
) -> Dict[str, Any]:
    """诊断/状态读面（computer_status 消费）。"""
    enabled = userPresenceEnabled()
    age = (
        user_activity.lastInputAgeSeconds()
        if idleSeconds is None
        else float(idleSeconds)
    )
    timeout = idleTimeoutSeconds()
    return {
        "presence_enabled": enabled,
        "idle_timeout_seconds": timeout,
        "idle_seconds": age,
        "user_active": bool(enabled and age is not None and float(age) < timeout),
        "grant_remaining_seconds": foregroundGrantRemaining(tenantId, sessionKey),
    }


def resetForTest() -> None:
    with _LOCK:
        _GRANTS.clear()
