# -*- coding: utf-8 -*-
"""会话级控制模式三态 + 滑动租约 + 自动降级（RA-3）。

语义（最小权限与既有能力兼顾）：
- view：只读观察（capability.readOnly 声明为真的工具）；变更类拒绝 `mode_view_only`。
- background：终端/远程/设备/文件类变更可用；不碰用户鼠标键盘屏幕——
  `interactive_desktop` 声明的 GUI 工具拒绝 `mode_background_no_gui`。
- operate：全量可用（默认档，与存量行为等价——不改变现有会话能力）。
- 成员资格**从工具声明投影**（R6）：readOnly → view 允许；interactive_desktop →
  operate；其余 computer_*/device_* 变更 → background 起。
- 显式 setMode 可带 TTL 租约：每次允许的调用滑动续期；到期自动降到 fallback
  （只允许 view|background，**永不降入 operate**），降级即递增帧代次（RA-1）。
- 默认档按渠道灰度：app_settings.advanced.desktop_control_mode（缺省 operate）
  与 desktop_control_mode_channels（如 {"mcp": "view"}）；默认值短缓存 2s，
  工具咽喉每调用判定零文件 I/O。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional, Tuple

MODE_VIEW = "view"
MODE_GUIDE = "guide"
MODE_BACKGROUND = "background"
MODE_OPERATE = "operate"
MODES = (MODE_VIEW, MODE_GUIDE, MODE_BACKGROUND, MODE_OPERATE)
FALLBACK_MODES = (MODE_VIEW, MODE_BACKGROUND)
DEFAULT_MODE = MODE_OPERATE

_MODE_RANK = {MODE_VIEW: 0, MODE_GUIDE: 0, MODE_BACKGROUND: 1, MODE_OPERATE: 2}
_MAX_TTL_SECONDS = 86_400.0
_DEFAULT_CACHE_TTL_SECONDS = 2.0

_LOCK = threading.RLock()
_modes: Dict[Tuple[str, str], Dict[str, Any]] = {}
_clockFn = time.monotonic
_defaultCache: Dict[str, Any] = {"at": None, "mode": DEFAULT_MODE, "channels": {}}


class ControlModeError(ValueError):
    """控制模式参数越界（模式/fallback 不在封闭词表）。"""


def _key(tenantId: Any, sessionKey: Any) -> Tuple[str, str]:
    return (str(tenantId or ""), str(sessionKey or ""))


def _bumpFrameEpoch(sessionKey: Optional[str]) -> None:
    try:
        from neurova.computer_use import frame_registry

        frame_registry.bumpEpoch(sessionKey or "")
    except Exception:  # noqa: BLE001 - 帧代次失效失败不影响模式状态
        pass


def _readDefaults(now: float) -> Dict[str, Any]:
    cached = _defaultCache
    at = cached.get("at")
    if at is not None and 0.0 <= now - float(at) < _DEFAULT_CACHE_TTL_SECONDS:
        return cached
    mode = DEFAULT_MODE
    channels: Dict[str, str] = {}
    try:
        from neurova.core.app_settings import get_advanced_settings

        settings = get_advanced_settings() or {}
        rawMode = str(settings.get("desktop_control_mode") or "").strip().lower()
        if rawMode in MODES:
            mode = rawMode
        rawChannels = settings.get("desktop_control_mode_channels")
        if isinstance(rawChannels, dict):
            for name, value in rawChannels.items():
                candidate = str(value or "").strip().lower()
                if candidate in MODES:
                    channels[str(name)] = candidate
    except Exception:  # noqa: BLE001 - 设置读取失败回默认（等价现状）
        pass
    cached.update({"at": now, "mode": mode, "channels": channels})
    return cached


def defaultModeFor(channel: Optional[str] = None, *, now: Optional[float] = None) -> str:
    """渠道/全局默认档（缺省 operate=现状）。"""
    current = float(_clockFn()) if now is None else float(now)
    defaults = _readDefaults(current)
    channelName = str(channel or "").strip().lower()
    if channelName and channelName in defaults["channels"]:
        return defaults["channels"][channelName]
    return defaults["mode"]


def _defaultFallback(mode: str) -> str:
    # 能力优先：operate 租约到期降到 background（终端/远程仍可用），其余降 view
    return MODE_BACKGROUND if mode == MODE_OPERATE else MODE_VIEW


def toolRequirement(toolName: str) -> str:
    """工具所需最低控制档（从既有声明投影，不手抄名单）。"""
    try:
        from neurova.builtin_tools import get_builtin_tool_capability, get_builtin_tool_flags

        capability = get_builtin_tool_capability(toolName)
        if capability is not None and capability.readOnly:
            return MODE_VIEW
        flags = get_builtin_tool_flags(toolName)
        if flags.get("interactive_desktop"):
            return MODE_OPERATE
        if str(toolName).startswith(("computer_", "device_")):
            return MODE_BACKGROUND
        return MODE_OPERATE
    except Exception:  # noqa: BLE001 - 声明取不到按最严档（不误放）
        return MODE_OPERATE


def modeAllows(mode: str, required: str) -> bool:
    return _MODE_RANK.get(str(mode), 0) >= _MODE_RANK.get(str(required), 2)


def fastPathAllows(
    sessionKey: Optional[str], toolName: str, *, channel: Optional[str] = None,
    now: Optional[float] = None,
) -> bool:
    """零身份解析快路径：无显式会话状态且默认档已允许该工具 → True（免租户解析）。

    有显式状态（含 TTL 租约）或默认档不够时返回 False，走完整 gateTool。
    """
    target = str(sessionKey or "")
    with _LOCK:
        if any(str(key[1]) == target for key in _modes):
            return False
    if channel is None:
        try:
            from neurova.core.turn_context import get_turn_channel

            channel = get_turn_channel()
        except Exception:  # noqa: BLE001
            channel = None
    current = float(_clockFn()) if now is None else float(now)
    defaultMode = defaultModeFor(channel, now=current)
    if defaultMode == MODE_GUIDE:
        return toolRequirement(toolName) == MODE_VIEW
    return modeAllows(defaultMode, toolRequirement(toolName))


def setMode(
    tenantId: str,
    sessionKey: str,
    mode: str,
    *,
    ttlSeconds: Any = 0,
    fallbackMode: Optional[str] = None,
    owner: str = "",
) -> Dict[str, Any]:
    """人工显式设置会话控制档（可带滑动 TTL 租约；fallback 禁 operate）。"""
    resolvedMode = str(mode or "").strip().lower()
    if resolvedMode not in MODES:
        raise ControlModeError(f"控制模式越界: {mode!r}（允许 {list(MODES)}）")
    if fallbackMode is not None:
        resolvedFallback = str(fallbackMode).strip().lower()
        if resolvedFallback not in FALLBACK_MODES:
            raise ControlModeError(
                f"fallback_mode 越界: {fallbackMode!r}（允许 {list(FALLBACK_MODES)}）")
    else:
        resolvedFallback = _defaultFallback(resolvedMode)
    try:
        ttl = max(0.0, min(float(ttlSeconds or 0), _MAX_TTL_SECONDS))
    except (TypeError, ValueError):
        ttl = 0.0
    now = float(_clockFn())
    key = _key(tenantId, sessionKey)
    with _LOCK:
        previous = _modes.get(key)
        previousMode = previous.get("mode") if previous else None
        _modes[key] = {
            "mode": resolvedMode,
            "fallback": resolvedFallback,
            "leaseTtl": ttl,
            "expiresAt": (now + ttl) if ttl > 0 else None,
            "updatedAt": now,
            "owner": str(owner or ""),
            "source": "session",
        }
    if previousMode != resolvedMode:
        _bumpFrameEpoch(sessionKey)
    return status(tenantId, sessionKey, now=now)


def clearMode(tenantId: str, sessionKey: str) -> Dict[str, Any]:
    """移除会话显式模式（回到默认档）。"""
    key = _key(tenantId, sessionKey)
    with _LOCK:
        _modes.pop(key, None)
    _bumpFrameEpoch(sessionKey)
    return status(tenantId, sessionKey)


def getMode(
    tenantId: str,
    sessionKey: str,
    *,
    channel: Optional[str] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """读取有效控制档（到期自动降级到 fallback 并递增帧代次）。"""
    current = float(_clockFn()) if now is None else float(now)
    key = _key(tenantId, sessionKey)
    downgradedFrom = ""
    with _LOCK:
        state = _modes.get(key)
        if state is not None:
            expiresAt = state.get("expiresAt")
            if expiresAt is not None and current >= float(expiresAt):
                downgradedFrom = str(state.get("mode") or "")
                state["mode"] = state.get("fallback") or MODE_VIEW
                state["expiresAt"] = None
                state["leaseTtl"] = 0.0
                state["updatedAt"] = current
                state["owner"] = "auto_downgrade"
                state["source"] = "lease_expired"
            remaining = 0.0
            if state.get("expiresAt") is not None:
                remaining = max(0.0, float(state["expiresAt"]) - current)
            view = {
                "mode": state["mode"],
                "fallback": state.get("fallback") or _defaultFallback(state["mode"]),
                "lease_remaining_seconds": round(remaining, 3),
                "source": state.get("source") or "session",
                "owner": state.get("owner") or "",
                "downgraded": bool(downgradedFrom),
                "downgraded_from": downgradedFrom,
                "channel": str(channel or ""),
            }
        else:
            resolvedChannel = channel
            if resolvedChannel is None:
                try:
                    from neurova.core.turn_context import get_turn_channel

                    resolvedChannel = get_turn_channel()
                except Exception:  # noqa: BLE001
                    resolvedChannel = None
            mode = defaultModeFor(resolvedChannel, now=current)
            view = {
                "mode": mode,
                "fallback": _defaultFallback(mode),
                "lease_remaining_seconds": 0.0,
                "source": "default",
                "owner": "",
                "downgraded": False,
                "downgraded_from": "",
                "channel": str(resolvedChannel or ""),
            }
    if downgradedFrom:
        _bumpFrameEpoch(sessionKey)
    return view


def _touchLease(tenantId: str, sessionKey: str, now: float) -> None:
    key = _key(tenantId, sessionKey)
    with _LOCK:
        state = _modes.get(key)
        if state is None:
            return
        expiresAt = state.get("expiresAt")
        ttl = float(state.get("leaseTtl") or 0.0)
        if expiresAt is not None and ttl > 0 and now < float(expiresAt):
            state["expiresAt"] = now + ttl
            state["updatedAt"] = now


def gateTool(
    tenantId: str,
    sessionKey: str,
    toolName: str,
    *,
    channel: Optional[str] = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """工具咽喉判定：允许返回 None（并滑动续期），拒绝返回 {code,message,...}。"""
    current = float(_clockFn()) if now is None else float(now)
    state = getMode(tenantId, sessionKey, channel=channel, now=current)
    mode = str(state["mode"])
    required = toolRequirement(toolName)
    if mode == MODE_GUIDE:
        if required == MODE_VIEW:
            _touchLease(tenantId, sessionKey, current)
            return None
        return {
            "code": "mode_guide_only",
            "message": (
                f"当前控制模式为 guide（向导/只观察：只允许观察与标注）：{toolName} "
                "属于变更动作被拒；请由人工操作或显式切换到 operate 档"
            ),
            "mode": mode,
            "required": required,
            "fallback": state.get("fallback"),
            "lease_remaining_seconds": state.get("lease_remaining_seconds", 0.0),
        }
    if modeAllows(mode, required):
        _touchLease(tenantId, sessionKey, current)
        return None
    if mode == MODE_VIEW:
        return {
            "code": "mode_view_only",
            "message": (
                f"当前控制模式为 view（只读观察）：{toolName} 属于 {required} 档，"
                "变更类动作被拒；请等待人工/控制面显式升档后再操作"
            ),
            "mode": mode,
            "required": required,
            "fallback": state.get("fallback"),
            "lease_remaining_seconds": state.get("lease_remaining_seconds", 0.0),
        }
    return {
        "code": "mode_background_no_gui",
        "message": (
            f"当前控制模式为 background（终端/远程/设备可用，不碰 GUI）：{toolName} "
            "需要 operate 档才能驱动鼠标/键盘/屏幕；请等待人工/控制面升档"
        ),
        "mode": mode,
        "required": required,
        "fallback": state.get("fallback"),
        "lease_remaining_seconds": state.get("lease_remaining_seconds", 0.0),
    }


def status(
    tenantId: str,
    sessionKey: str,
    *,
    channel: Optional[str] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    state = getMode(tenantId, sessionKey, channel=channel, now=now)
    return {
        "tenant_id": str(tenantId or ""),
        "session_id": str(sessionKey or ""),
        **state,
    }


def resetForTest() -> None:
    """测试隔离：清空模式状态与默认缓存（生产勿调）。"""
    global _clockFn
    with _LOCK:
        _modes.clear()
        _defaultCache.update({"at": None, "mode": DEFAULT_MODE, "channels": {}})
        _clockFn = time.monotonic


def _setClockForTest(fn) -> None:
    """测试注入时钟（None=恢复系统单调钟；生产勿调）。"""
    global _clockFn
    _clockFn = fn if fn is not None else time.monotonic


__all__ = [
    "MODE_VIEW",
    "MODE_GUIDE",
    "MODE_BACKGROUND",
    "MODE_OPERATE",
    "MODES",
    "FALLBACK_MODES",
    "DEFAULT_MODE",
    "ControlModeError",
    "defaultModeFor",
    "toolRequirement",
    "modeAllows",
    "fastPathAllows",
    "setMode",
    "clearMode",
    "getMode",
    "gateTool",
    "status",
    "resetForTest",
    "_setClockForTest",
]
