# -*- coding: utf-8 -*-
"""用户物理输入在场探测（J3）——Windows GetLastInputInfo，跨平台安全降级。

只回答"距上一次物理键鼠输入过了多少秒"；不做钩子、不吞输入、不修改桌面。
探测失败/非 Windows 返回 None（未知）——调用方不得把 None 当 0（那会把
"不知道"误判成"用户正在操作"），也不得当无穷大（那会静默放行前台）。
"""
from __future__ import annotations

import os
import threading
from typing import Any, Callable, Optional

__all__ = [
    "lastInputAgeSeconds",
    "setForTest",
    "resetForTest",
]

_LOCK = threading.RLock()
_NO_OVERRIDE = object()
_OVERRIDE: Any = _NO_OVERRIDE


def lastInputAgeSeconds(
    *,
    api: Optional[Callable[[], Optional[float]]] = None,
    now: Optional[Callable[[], float]] = None,
) -> Optional[float]:
    """距上一次物理输入的秒数；不可用返回 None（未知）。

    api 注入用于测试/其它平台适配器：返回秒数或 None。
    """
    if api is not None:
        return api()
    with _LOCK:
        override = _OVERRIDE
    if override is not _NO_OVERRIDE:
        return override
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("dwTime", wintypes.DWORD),
            ]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        tick = ctypes.windll.kernel32.GetTickCount()
        elapsed_ms = (int(tick) - int(info.dwTime)) & 0xFFFFFFFF
        return round(elapsed_ms / 1000.0, 3)
    except Exception:  # noqa: BLE001 - 探测失败按未知（不臆造在场/空闲）
        return None


def setForTest(value: Optional[float]) -> None:
    """测试隔离：固定探测值（None=未知）。"""
    global _OVERRIDE
    with _LOCK:
        _OVERRIDE = value


def resetForTest() -> None:
    global _OVERRIDE
    with _LOCK:
        _OVERRIDE = _NO_OVERRIDE
