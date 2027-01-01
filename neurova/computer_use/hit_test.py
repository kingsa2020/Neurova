# -*- coding: utf-8 -*-
"""指针动作命中预检（AS-3）——防弹窗/焦点抢走后点到错窗口。

对 global_input 指针动作（click/click_mark/drag/scroll 及快批坐标锚点），
派发前用 `WindowFromPoint` / 前台窗口 / 窗口几何比对：
- 命中窗根祖先 == 前台窗根祖先 == 目标窗根祖先；
- 所有点（拖拽起点+终点）必须命中目标窗且落在目标窗矩形内；
- 几何缺失、平台无 Win32 能力一律 `hit_test_unverifiable`（fail-closed）。

默认不改变存量行为；策略 `computer_use_policy.hit_test: true` 或环境变量
`NEUROVA_CU_HIT_TEST=on` 启用（`off` 显式关闭）。Windows 落地，macOS/Linux
如实标 gap（默认探针返回 None → 启用时 fail-closed）。
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, Optional

__all__ = [
    "HIT_TEST_ENV",
    "hitTestEnabled",
    "preflightPointerAction",
    "defaultProbes",
]

HIT_TEST_ENV = "NEUROVA_CU_HIT_TEST"

_POINTER_TOOLS = frozenset(
    {
        "computer_click",
        "computer_click_mark",
        "computer_drag",
        "computer_scroll",
    }
)


def hitTestEnabled(policy: Optional[Dict[str, Any]] = None) -> bool:
    """命中预检开关：env 显式优先，其次策略 hit_test；缺省关（存量行为不变）。"""
    raw = os.environ.get(HIT_TEST_ENV)
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower() in ("1", "true", "yes", "on", "enforce")
    if isinstance(policy, dict):
        value = policy.get("hit_test")
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on", "enforce")
    return False


def _win32Probes() -> Dict[str, Callable[..., Any]]:
    """Windows 原生探针（惰性 ctypes；非 Windows 返回全 None 探针）。"""
    if os.name != "nt":
        return {
            "point": lambda x, y: None,
            "foreground": lambda: None,
            "rect": lambda hwnd: None,
            "root": lambda hwnd: hwnd,
            "title": lambda hwnd: None,
        }
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG),
            ]

        user32.WindowFromPoint.argtypes = [POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        def _point(x: float, y: float) -> Optional[int]:
            try:
                hwnd = user32.WindowFromPoint(POINT(int(x), int(y)))
                return int(hwnd) if hwnd else None
            except Exception:  # noqa: BLE001
                return None

        def _foreground() -> Optional[int]:
            try:
                hwnd = user32.GetForegroundWindow()
                return int(hwnd) if hwnd else None
            except Exception:  # noqa: BLE001
                return None

        def _root(hwnd: Any) -> Any:
            try:
                root = user32.GetAncestor(wintypes.HWND(int(hwnd)), 2)  # GA_ROOT
                return int(root) if root else int(hwnd)
            except Exception:  # noqa: BLE001
                return hwnd

        def _rect(hwnd: Any) -> Optional[tuple]:
            try:
                rect = RECT()
                if not user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(rect)):
                    return None
                return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
            except Exception:  # noqa: BLE001
                return None

        def _title(hwnd: Any) -> Optional[str]:
            try:
                length = int(user32.GetWindowTextLengthW(wintypes.HWND(int(hwnd))))
                if length <= 0:
                    return None
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(wintypes.HWND(int(hwnd)), buf, length + 1)
                return buf.value or None
            except Exception:  # noqa: BLE001
                return None

        return {
            "point": _point,
            "foreground": _foreground,
            "rect": _rect,
            "root": _root,
            "title": _title,
        }
    except Exception:  # noqa: BLE001 - ctypes/API 不可用按平台 gap
        return {
            "point": lambda x, y: None,
            "foreground": lambda: None,
            "rect": lambda hwnd: None,
            "root": lambda hwnd: hwnd,
            "title": lambda hwnd: None,
        }


def defaultProbes() -> Dict[str, Callable[..., Any]]:
    return _win32Probes()


def _screenPoints(
    toolName: str, params: Dict[str, Any], manager: Any
) -> Optional[list]:
    def _convert(x: Any, y: Any) -> Optional[tuple]:
        try:
            px, py = float(x), float(y)
        except (TypeError, ValueError):
            return None
        if manager is not None and hasattr(manager, "convert_screenshot_point"):
            try:
                sx, sy = manager.convert_screenshot_point(px, py)
                return float(sx), float(sy)
            except Exception:  # noqa: BLE001 - 坐标换算失败按无几何
                return None
        return px, py

    if toolName == "computer_click":
        point = _convert(params.get("x"), params.get("y"))
        return [point] if point else None
    if toolName == "computer_drag":
        start = _convert(params.get("start_x"), params.get("start_y"))
        end = _convert(params.get("end_x"), params.get("end_y"))
        if start is None or end is None:
            return None
        return [start, end]
    if toolName == "computer_scroll":
        if params.get("x") is not None and params.get("y") is not None:
            point = _convert(params.get("x"), params.get("y"))
            return [point] if point else None
        return None
    return None


def preflightPointerAction(
    toolName: str,
    params: Optional[Dict[str, Any]],
    *,
    probes: Optional[Dict[str, Callable[..., Any]]] = None,
    policy: Optional[Dict[str, Any]] = None,
    manager: Any = None,
) -> Optional[Dict[str, Any]]:
    """指针命中预检：None=放行，dict=拒绝（reason=hit_test_mismatch/unverifiable）。"""
    if not hitTestEnabled(policy):
        return None
    tool = str(toolName or "")
    if tool not in _POINTER_TOOLS:
        return None
    safeParams = params if isinstance(params, dict) else {}
    active = probes if probes is not None else defaultProbes()

    def _deny(reason: str, message: str, **details: Any) -> Dict[str, Any]:
        return {"reason": reason, "message": message, "details": details}

    points = _screenPoints(tool, safeParams, manager)
    if not points:
        return _deny(
            "hit_test_unverifiable",
            "指针命中预检缺少可用屏幕坐标（无点/无光标几何），按拒绝处理",
            tool=tool,
        )
    foreground = active.get("foreground", lambda: None)()
    if foreground is None:
        return _deny(
            "hit_test_unverifiable",
            "无法读取前台窗口句柄，命中预检不可判定（fail-closed）",
            tool=tool,
        )
    expected = safeParams.get("target_hwnd") or safeParams.get("hwnd") or safeParams.get("surface_hwnd")
    if expected is None:
        expected = foreground
    try:
        expectedInt = int(expected)
        foregroundInt = int(foreground)
    except (TypeError, ValueError):
        return _deny(
            "hit_test_unverifiable",
            "窗口句柄非法，命中预检不可判定（fail-closed）",
            tool=tool,
        )
    rootFn = active.get("root", lambda hwnd: hwnd)
    expectedRoot = rootFn(expectedInt)
    foregroundRoot = rootFn(foregroundInt)
    if expectedRoot != foregroundRoot:
        return _deny(
            "hit_test_mismatch",
            "目标窗口与当前前台窗口不一致（焦点/窗口身份已漂移）",
            tool=tool,
            expected_hwnd=expectedInt,
            foreground_hwnd=foregroundInt,
        )
    requestedTitle = safeParams.get("window_title")
    if isinstance(requestedTitle, str) and requestedTitle.strip():
        titleFn = active.get("title")
        actualTitle = titleFn(expectedInt) if callable(titleFn) else None
        if actualTitle is None:
            return _deny(
                "hit_test_unverifiable",
                "无法读取目标窗口标题，命中预检不可判定（fail-closed）",
                tool=tool,
            )
        if requestedTitle.strip().lower() not in str(actualTitle).lower():
            return _deny(
                "hit_test_mismatch",
                f"窗口标题与目标不一致：期望包含 {requestedTitle!r}，实际 {actualTitle!r}",
                tool=tool,
                expected_title=requestedTitle,
                actual_title=actualTitle,
            )
    rectFn = active.get("rect", lambda hwnd: None)
    rect = rectFn(expectedInt)
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return _deny(
            "hit_test_unverifiable",
            "无法读取目标窗口几何矩形，命中预检不可判定（fail-closed）",
            tool=tool,
        )
    try:
        left, top, right, bottom = (int(v) for v in rect)
    except (TypeError, ValueError):
        return _deny(
            "hit_test_unverifiable",
            "目标窗口几何非法，命中预检不可判定（fail-closed）",
            tool=tool,
        )
    pointFn = active.get("point", lambda x, y: None)
    for sx, sy in points:
        if not (left <= sx < right and top <= sy < bottom):
            return _deny(
                "hit_test_mismatch",
                f"指针坐标 ({int(sx)}, {int(sy)}) 不在目标窗口几何内",
                tool=tool,
                point=[sx, sy],
                rect=[left, top, right, bottom],
            )
        hit = pointFn(sx, sy)
        if hit is None:
            return _deny(
                "hit_test_unverifiable",
                "WindowFromPoint 未返回命中窗口，命中预检不可判定（fail-closed）",
                tool=tool,
                point=[sx, sy],
            )
        if rootFn(hit) != expectedRoot:
            return _deny(
                "hit_test_mismatch",
                f"指针坐标 ({int(sx)}, {int(sy)}) 命中窗口 {hit} 与目标窗口 {expectedInt} 不一致",
                tool=tool,
                point=[sx, sy],
                hit_hwnd=hit,
                expected_hwnd=expectedInt,
            )
    return None
