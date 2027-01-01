# -*- coding: utf-8 -*-
"""物理输入即时接管（AS-4）——人一碰键鼠，Agent 立刻让位并释放按住输入。

能力更强路径：Windows 上安装低层键鼠钩子（WH_KEYBOARD_LL / WH_MOUSE_LL），
按注入标志位（LLKHF_INJECTED / LLMHF_INJECTED）过滤掉 Agent 自己的合成
输入，只把**物理输入**视为接管信号；钩子不可用时降级为 `GetLastInputInfo`
轮询（合成输入静默窗内忽略，避免自触发）。触发后：
1. 置 `desktop_pause`（cause=physical_takeover，handoff_ready/local_resume_required=True）；
2. 释放仍按住的合成键与鼠标键（keyUp/mouseUp）；
3. 通知快批/拖拽动作中止剩余步骤（`takeoverRequested()`）。
恢复走既有本地人工恢复（REST `resumeSession`）——外部模型侧不能自行恢复。
"""
from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

__all__ = [
    "PHYSICAL_TAKEOVER_CAUSE",
    "triggerTakeover",
    "takeoverRequested",
    "monitorAction",
    "activeMonitor",
    "resetForTest",
    "resetTakeoverForTest",
    "releaseHeldSyntheticInputs",
    "detectInputTransition",
    "syntheticInputQuietWindowS",
    "noteSyntheticInput",
]

logger = logging.getLogger(__name__)

PHYSICAL_TAKEOVER_CAUSE = "physical_takeover"
HOOK_ENV = "NEUROVA_CU_PHYSICAL_HOOK"
QUIET_ENV = "NEUROVA_CU_SYNTHETIC_QUIET_S"
DEFAULT_QUIET_SECONDS = 0.15
POLL_INTERVAL_SECONDS = 0.03

_LOCK = threading.RLock()
_ACTIVE: Optional[Dict[str, Any]] = None
_ACTIVE_DEPTH = 0
_TAKEOVER_TRIGGERED = False
_TRIGGERED_SESSION: Tuple[str, str] = ("", "")
_LAST_TAKEOVER: Optional[Dict[str, Any]] = None
_PHYSICAL_EVENT = threading.Event()
_SYNTHETIC_TIMESTAMP: Optional[float] = None
_WATCHER_STARTED = False
_WATCHER_LOCK = threading.RLock()


def syntheticInputQuietWindowS() -> float:
    raw = os.environ.get(QUIET_ENV)
    if raw is not None and str(raw).strip():
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return DEFAULT_QUIET_SECONDS


def noteSyntheticInput() -> None:
    """Agent 合成输入发生：记录时间戳，供轮询降级路径抑制自触发。"""
    global _SYNTHETIC_TIMESTAMP
    with _LOCK:
        _SYNTHETIC_TIMESTAMP = time.monotonic()


def _lastSyntheticAge() -> Optional[float]:
    with _LOCK:
        if _SYNTHETIC_TIMESTAMP is None:
            return None
        return max(0.0, time.monotonic() - _SYNTHETIC_TIMESTAMP)


def detectInputTransition(
    previousAge: Optional[float],
    currentAge: Optional[float],
    *,
    lastSyntheticAge: Optional[float] = None,
    monitorAge: Optional[float] = None,
    quietWindowS: Optional[float] = None,
) -> bool:
    """轮询降级判据：输入年龄骤降且不在最近合成输入静默窗内。"""
    if previousAge is None or currentAge is None:
        return False
    quiet = syntheticInputQuietWindowS() if quietWindowS is None else float(quietWindowS)
    if lastSyntheticAge is not None and float(lastSyntheticAge) <= quiet:
        return False
    drop = float(previousAge) - float(currentAge)
    return drop >= 0.05


def releaseHeldSyntheticInputs() -> None:
    """尽力释放仍按住的合成键/鼠标键（失败逐项忽略，不改暂停事实）。"""
    try:
        from neurova.computer_use.input_pacing import loadPyAutoGUI

        pyautogui = loadPyAutoGUI()
    except Exception:  # noqa: BLE001 - 输入依赖不可用则无键可放
        return
    for button in ("left", "right", "middle"):
        try:
            pyautogui.mouseUp(button=button)
        except Exception:  # noqa: BLE001
            pass
    for key in ("shift", "ctrl", "alt", "win", "command", "space", "enter", "tab"):
        try:
            pyautogui.keyUp(key)
        except Exception:  # noqa: BLE001
            pass


def _resolveSession(
    tenantId: Optional[str], sessionKey: Optional[str]
) -> Tuple[str, str]:
    with _LOCK:
        active = _ACTIVE or {}
        tenant = str(tenantId if tenantId is not None else active.get("tenant_id") or "")
        session = str(sessionKey if sessionKey is not None else active.get("session_key") or "")
    if not tenant or not session:
        try:
            from neurova.auth.user_group_model import currentUserTenantId
            from neurova.core.turn_context import get_turn_session_id

            if not tenant:
                tenant = str(currentUserTenantId() or "")
            if not session:
                session = str(get_turn_session_id() or "")
        except Exception:  # noqa: BLE001
            pass
    return tenant, session


def triggerTakeover(
    *,
    tenantId: Optional[str] = None,
    sessionKey: Optional[str] = None,
    source: str = "physical",
) -> Optional[Dict[str, Any]]:
    """执行物理接管：暂停会话 + 释放按住输入（同会话幂等，不重复释放）。"""
    global _TAKEOVER_TRIGGERED, _TRIGGERED_SESSION, _LAST_TAKEOVER
    tenant, session = _resolveSession(tenantId, sessionKey)
    if not tenant and not session:
        return None
    sessionTuple = (tenant, session)
    with _LOCK:
        if _TAKEOVER_TRIGGERED and _TRIGGERED_SESSION == sessionTuple:
            try:
                from neurova.computer_use import desktop_pause

                stillPaused = desktop_pause.checkPaused(tenant, session)
            except Exception:  # noqa: BLE001 - 状态不可读按仍暂停（防重复释放）
                stillPaused = True
            if stillPaused:
                return dict(_LAST_TAKEOVER or {"paused": True, "cause": PHYSICAL_TAKEOVER_CAUSE})
            _TAKEOVER_TRIGGERED = False
            _LAST_TAKEOVER = None
        _TAKEOVER_TRIGGERED = True
        _TRIGGERED_SESSION = sessionTuple
        _LAST_TAKEOVER = {
            "paused": False,
            "cause": PHYSICAL_TAKEOVER_CAUSE,
            "tenant_id": tenant,
            "session_id": session,
            "source": str(source or "physical"),
            "handoff_ready": True,
            "local_resume_required": True,
        }
    try:
        from neurova.computer_use import desktop_pause

        desktop_pause.pauseSession(
            tenant,
            session,
            "local_user",
            cause=PHYSICAL_TAKEOVER_CAUSE,
            handoffReady=True,
            localResumeRequired=True,
        )
    except Exception as exc:  # noqa: BLE001 - 暂停位写失败仍需释放输入
        logger.warning("物理接管暂停位写入失败: %s", exc)
    releaseHeldSyntheticInputs()
    with _LOCK:
        if _LAST_TAKEOVER is not None:
            _LAST_TAKEOVER["paused"] = True
        return dict(_LAST_TAKEOVER or {"paused": True, "cause": PHYSICAL_TAKEOVER_CAUSE})


def takeoverRequested() -> bool:
    with _LOCK:
        return bool(_TAKEOVER_TRIGGERED)


def activeMonitor() -> Optional[Dict[str, Any]]:
    with _LOCK:
        return dict(_ACTIVE) if _ACTIVE is not None else None


# ── Windows 低层钩子（过滤注入事件，仅物理输入触发）──────────────────


def _runWindowsHook(ready: threading.Event, state: Dict[str, Any]) -> None:
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("pt", wintypes.POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD),
                ("pt", wintypes.POINT),
            ]

        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD
        ]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.CallNextHookEx.argtypes = [
            ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p

        def makeProc(isKeyboard: bool):
            def _proc(nCode, wParam, lParam):
                if nCode >= 0:
                    try:
                        if isKeyboard:
                            data = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                            injected = bool(int(data.flags) & 0x10)  # LLKHF_INJECTED
                        else:
                            data = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                            injected = bool(int(data.flags) & 0x01)  # LLMHF_INJECTED
                        if not injected:
                            _PHYSICAL_EVENT.set()
                    except Exception:  # noqa: BLE001 - 钩子回调异常不外抛
                        pass
                return user32.CallNextHookEx(None, nCode, wParam, lParam)

            return HOOKPROC(_proc)

        moduleHandle = kernel32.GetModuleHandleW(None)
        keyboardProc = makeProc(True)
        mouseProc = makeProc(False)
        keyboardHook = user32.SetWindowsHookExW(13, keyboardProc, moduleHandle, 0)
        mouseHook = user32.SetWindowsHookExW(14, mouseProc, moduleHandle, 0)
        if not keyboardHook and not mouseHook:
            state["ok"] = False
            ready.set()
            return
        state["ok"] = True
        state["keyboard"] = keyboardProc
        state["mouse"] = mouseProc
        ready.set()
        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if keyboardHook:
            user32.UnhookWindowsHookEx(keyboardHook)
        if mouseHook:
            user32.UnhookWindowsHookEx(mouseHook)
    except Exception:  # noqa: BLE001 - 钩子不可用走降级轮询
        state["ok"] = False
        ready.set()


def _startHookThread() -> bool:
    if os.name != "nt":
        return False
    if str(os.environ.get(HOOK_ENV, "")).strip().lower() in ("off", "0", "false", "no", "poll"):
        return False
    ready = threading.Event()
    state: Dict[str, Any] = {"ok": False}
    thread = threading.Thread(
        target=_runWindowsHook, args=(ready, state),
        name="neurova-physical-hook", daemon=True,
    )
    thread.start()
    if not ready.wait(0.5):
        return False
    return bool(state.get("ok"))


def _triggerFromWatcher(source: str) -> None:
    with _LOCK:
        active = _ACTIVE
    if not active:
        return
    triggerTakeover(
        tenantId=active.get("tenant_id"),
        sessionKey=active.get("session_key"),
        source=source,
    )


def _watchLoop(useHook: bool) -> None:
    if useHook:
        while True:
            if _PHYSICAL_EVENT.wait(0.05):
                _PHYSICAL_EVENT.clear()
                _triggerFromWatcher("physical_hook")
        return
    previousAge: Optional[float] = None
    while True:
        time.sleep(POLL_INTERVAL_SECONDS)
        with _LOCK:
            active = _ACTIVE
        if not active:
            previousAge = None
            continue
        try:
            from neurova.computer_use import user_activity

            currentAge = user_activity.lastInputAgeSeconds()
        except Exception:  # noqa: BLE001
            currentAge = None
        if detectInputTransition(
            previousAge, currentAge,
            lastSyntheticAge=_lastSyntheticAge(),
            monitorAge=time.monotonic(),
            quietWindowS=syntheticInputQuietWindowS(),
        ):
            _triggerFromWatcher("physical_poll")
        previousAge = currentAge


def _ensureWatcher() -> None:
    global _WATCHER_STARTED
    with _WATCHER_LOCK:
        if _WATCHER_STARTED:
            return
        useHook = False
        if os.name == "nt":
            useHook = _startHookThread()
        thread = threading.Thread(
            target=_watchLoop, args=(useHook,),
            name="neurova-physical-watcher", daemon=True,
        )
        thread.start()
        _WATCHER_STARTED = True


@contextlib.contextmanager
def monitorAction(
    tenantId: str, sessionKey: str, *, startWatcher: bool = True
):
    """在关键输入动作/快批期间登记当前会话，物理输入到达即触发接管。"""
    global _ACTIVE, _ACTIVE_DEPTH
    with _LOCK:
        if _ACTIVE is None:
            _ACTIVE = {
                "tenant_id": str(tenantId or ""),
                "session_key": str(sessionKey or ""),
                "started_at": time.monotonic(),
            }
        _ACTIVE_DEPTH += 1
    if startWatcher:
        try:
            _ensureWatcher()
        except Exception:  # noqa: BLE001 - 监视器起不来不阻断动作（仍靠边界巡检）
            pass
    try:
        yield True
    finally:
        with _LOCK:
            _ACTIVE_DEPTH = max(0, _ACTIVE_DEPTH - 1)
            if _ACTIVE_DEPTH == 0:
                _ACTIVE = None


def resetTakeoverForTest() -> None:
    global _TAKEOVER_TRIGGERED, _TRIGGERED_SESSION, _LAST_TAKEOVER
    with _LOCK:
        _TAKEOVER_TRIGGERED = False
        _TRIGGERED_SESSION = ("", "")
        _LAST_TAKEOVER = None
    _PHYSICAL_EVENT.clear()


def resetForTest() -> None:
    """测试隔离：清活动监视与接管状态（watcher 后台线程保持静默）。"""
    global _ACTIVE, _ACTIVE_DEPTH, _SYNTHETIC_TIMESTAMP
    with _LOCK:
        _ACTIVE = None
        _ACTIVE_DEPTH = 0
        _SYNTHETIC_TIMESTAMP = None
    resetTakeoverForTest()
