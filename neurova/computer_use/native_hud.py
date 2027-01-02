# -*- coding: utf-8 -*-
"""R3 原生 click-through / 截图外 HUD（Windows 先行）。

- **数据源单一**：只消费既有实时覆盖层状态（`computer_action(tool=realtime,
  kind=overlay)` 帧的 `payload.overlay` 五键，经 `overlay.buildOverlayStatePayload`
  归一；与 Web 面板同一份事件、同一 revision 单调游标与 TTL 语义），不造第二套协议；
- **窗口**：Win32 `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW |
  WS_EX_TOPMOST | WS_EX_NOACTIVATE` + 色键透明（`LWA_COLORKEY`），鼠标穿透不挡用户
  操作、不抢焦点、不进任务栏；
- **截图外**：`SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` 并读回校验；不可用时
  依次降级 `WDA_MONITOR` → `none`，降级原因/错误码如实进状态读面，不静默；
- **渲染**：GDI 绘制 notes（文本/坐标/颜色）、marks 四形状（point/box/circle/arrow）
  与 summary 退化文本；坐标按既有 `screen_metadata` 从 `frame_px` 映射（与
  `screenshot_px_to_screen_point` 同一口径）；
- **生命周期**：会话启动时按开关创建、overlay 事件更新、clear/clear_all 清空、TTL
  到期本地剔除、会话停止/自终止回收；HUD 任何失败只记入状态读面，不拖垮实时会话/主窗口；
- **开关默认关**：env `NEUROVA_CU_NATIVE_HUD`（1/true/yes/on 开启；off/0/false/no 关闭；
  未设/非法 → 关，非法值 `source=env_invalid` 如实标注）。Web 面板渲染不受此开关影响；
- **边界**：Windows 先行（macOS/Linux 如实 `platform_unsupported`）；全局快捷键未接入
  （Tauri 壳无 `tauri-plugin-global-shortcut`；Web 双击 Esc 经既有停止端点间接停 HUD）。
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple

from neurova.computer_use.overlay import buildOverlayStatePayload
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "HUD_ENV",
    "HUD_WINDOW_CLASS",
    "HUD_DEFAULT_TITLE",
    "HUD_DEFAULT_ENABLED",
    "WS_EX_TRANSPARENT",
    "WS_EX_TOOLWINDOW",
    "WS_EX_TOPMOST",
    "WS_EX_LAYERED",
    "WS_EX_NOACTIVATE",
    "WDA_NONE",
    "WDA_MONITOR",
    "WDA_EXCLUDEFROMCAPTURE",
    "nativeHudConfig",
    "HudOverlayModel",
    "buildRenderPlan",
    "readWindowStyles",
    "readDisplayAffinity",
    "applyDisplayAffinity",
    "findHudWindow",
    "NativeOverlayHud",
    "startNativeHud",
    "applyNativeHudOverlay",
    "stopNativeHud",
    "nativeHudStatus",
    "nativeHudSummary",
    "resetNativeHudForTest",
]

HUD_ENV = "NEUROVA_CU_NATIVE_HUD"
HUD_WINDOW_CLASS = "NeurovaOverlayHud"
HUD_DEFAULT_TITLE = "NeurovaOverlayHud"
HUD_DEFAULT_ENABLED = False

# Win32 常量（单源定义；不在测试/端点另抄一份）
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_POPUP = 0x80000000
GWL_EXSTYLE = -20
WDA_NONE = 0x0
WDA_MONITOR = 0x1
WDA_EXCLUDEFROMCAPTURE = 0x11
LWA_COLORKEY = 0x1
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_ERASEBKGND = 0x0014
WM_TIMER = 0x0113
WM_APP = 0x8000
WM_APP_REFRESH = WM_APP + 1
HUD_TIMER_ID = 1
HUD_TIMER_MS = 100
HUD_EX_STYLE = (
    WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE
)

# GDI 绘制常量与调色板（原生 HUD 无 CSS 变量；默认注记颜色与 Web 面板语义一致：
# note.color 合法十六进制时同时作文字色与边框色，未给时走 HUD 默认色）
HUD_COLOR_KEY = 0x00FF00FF  # COLORREF: RGB(255, 0, 255) 洋红键色
DT_LEFT = 0x0000
DT_TOP = 0x0000
DT_WORDBREAK = 0x0010
DT_CALCRECT = 0x0400
DT_NOPREFIX = 0x0800
MARK_RGB = (255, 77, 79)
NOTE_DEFAULT_TEXT_RGB = (255, 255, 255)
NOTE_DEFAULT_BORDER_RGB = (255, 209, 102)
NOTE_BG_RGB = (24, 28, 38)
SUMMARY_TEXT_RGB = (255, 255, 255)
SUMMARY_BG_RGB = (24, 28, 38)
SUMMARY_BORDER_RGB = (110, 168, 254)
LABEL_TEXT_RGB = (255, 255, 255)
LABEL_BG_RGB = (24, 28, 38)

_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_MAX_SUMMARY_CHARS = 400


def _platformSupported() -> bool:
    return os.name == "nt"


def nativeHudConfig(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """原生 HUD 开关单源：默认关；env 显式 on/off；非法值如实标注 env_invalid。"""
    source: Mapping[str, str] = os.environ if env is None else env
    raw = str(source.get(HUD_ENV, "") or "").strip()
    lowered = raw.lower()
    if not lowered:
        enabled, origin = False, "default"
    elif lowered in ("1", "true", "yes", "on"):
        enabled, origin = True, "env"
    elif lowered in ("0", "false", "no", "off"):
        enabled, origin = False, "env"
    else:
        enabled, origin = False, "env_invalid"
    return {
        "env": HUD_ENV,
        "enabled": bool(enabled),
        "source": origin,
        "requested": raw if origin == "env_invalid" else "",
        "default_enabled": HUD_DEFAULT_ENABLED,
    }


def _configFields() -> Dict[str, Any]:
    cfg = nativeHudConfig()
    return {
        "enabled": cfg["enabled"],
        "source": cfg["source"],
        "requested": cfg["requested"],
        "env": cfg["env"],
        "default_enabled": cfg["default_enabled"],
    }


def _sha256Text(text: Any) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _redactOverlayState(state: Mapping[str, Any]) -> Dict[str, Any]:
    """状态读面脱敏：note 原文只留在内存事件/WS 展示帧与绘制中，读面只给长度与摘要哈希。"""
    marks = [dict(mark) for mark in (state.get("marks") or []) if isinstance(mark, Mapping)]
    notes: List[Dict[str, Any]] = []
    for note in state.get("notes") or []:
        if not isinstance(note, Mapping):
            continue
        clean = {key: value for key, value in note.items() if key != "text"}
        text = str(note.get("text") or "")
        clean["text_len"] = len(text)
        clean["text_sha256"] = _sha256Text(text)
        notes.append(clean)
    summary = str(state.get("summary") or "")
    return {
        "marks": marks,
        "notes": notes,
        "summary_len": len(summary),
        "summary_sha256": _sha256Text(summary) if summary else "",
        "revision": int(state.get("revision") or 0),
        "coordinate_space": str(state.get("coordinate_space") or "frame_px"),
    }


def _isNumber(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def parseHexColor(value: Any) -> Optional[Tuple[int, int, int]]:
    """解析覆盖层合法十六进制色值（#RGB / #RRGGBB / #RRGGBBAA）为 RGB 元组。"""
    text = str(value or "").strip()
    match = _COLOR_RE.match(text)
    if not match:
        return None
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    elif len(digits) == 8:
        digits = digits[:6]
    return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)


def _rgbToColorRef(rgb: Tuple[int, int, int]) -> int:
    r, g, b = (int(rgb[0]) & 0xFF, int(rgb[1]) & 0xFF, int(rgb[2]) & 0xFF)
    return r | (g << 8) | (b << 16)


def _noteTtlKey(note: Mapping[str, Any]) -> str:
    noteId = str(note.get("id") or "").strip()
    if noteId:
        return f"id:{noteId}"
    return f"text:{note.get('text', '')}|{note.get('x', '')}|{note.get('y', '')}"


def _dropExpiredSummary(summary: str, expired: List[Mapping[str, Any]]) -> str:
    """本地 TTL 到期后从摘要退化文本剔除已过期 note 片段（与前端同语义）。"""
    if not summary or not expired:
        return summary
    kept: List[str] = []
    for part in summary.split("；"):
        trimmed = part.strip()
        if trimmed.startswith("注记「"):
            if any(
                trimmed == f"注记「{note.get('text', '')}」"
                or str(note.get("text", "")) in trimmed
                for note in expired
            ):
                continue
        kept.append(part)
    return "；".join(kept)[:_MAX_SUMMARY_CHARS]


class HudOverlayModel:
    """原生 HUD 覆盖层状态机（与后端 OverlayBoard / 前端 useComputerPanel 同语义）。

    - 输入经 `overlay.buildOverlayStatePayload` 归一（字段校验、上限 32/32、无像素）；
    - 带 revision 时按单调递增消费（`<=` 游标丢弃），旧四形状无 revision 帧兼容；
    - clear/clear_all 空快照清空 marks/notes/summary 并推进 revision；
    - notes 的 ttlMs>0 按收到时刻 + ttlMs 到期（已有未来到期时刻沿用，与前端一致）。
    """

    def __init__(self, *, clock: Any = None) -> None:
        self._lock = threading.RLock()
        self._clock = clock or time.monotonic
        self._revision = -1
        self._marks: List[Dict[str, Any]] = []
        self._notes: List[Dict[str, Any]] = []
        self._summary = ""
        self._coordinateSpace = "frame_px"
        self._expiryByKey: Dict[str, float] = {}
        self._applied = 0
        self._ignored = 0
        self._cleared = 0

    def _now(self, now: Any = None) -> float:
        if _isNumber(now):
            return float(now)
        try:
            return float(self._clock())
        except Exception as exc:  # noqa: BLE001 - 时钟异常按当前时刻兜底
            logger.debug("HUD 时钟读取失败: %s", type(exc).__name__)
            return time.monotonic()

    def _trackExpiries(self, notes: List[Dict[str, Any]], nowSec: float) -> None:
        nextMap: Dict[str, float] = {}
        for note in notes:
            ttl = note.get("ttlMs")
            if not _isNumber(ttl) or float(ttl) <= 0:
                continue
            key = _noteTtlKey(note)
            prior = self._expiryByKey.get(key)
            if prior is not None and prior > nowSec:
                nextMap[key] = prior
            else:
                nextMap[key] = nowSec + float(ttl) / 1000.0
        self._expiryByKey = nextMap

    def apply(self, rawState: Any, now: Any = None) -> Dict[str, Any]:
        raw = rawState if isinstance(rawState, dict) else {}
        hasRevision = _isNumber(raw.get("revision")) and float(raw.get("revision")) >= 0
        normalized = buildOverlayStatePayload(raw)
        nowSec = self._now(now)
        with self._lock:
            if hasRevision:
                rev = int(normalized["revision"])
                if rev <= self._revision:
                    self._ignored += 1
                    return {
                        "applied": False,
                        "ignored": "stale_revision",
                        "revision": rev,
                        "current": max(0, self._revision),
                    }
                self._revision = rev
            marks = normalized["marks"]
            notes = normalized["notes"]
            summary = normalized["summary"]
            self._coordinateSpace = str(normalized.get("coordinate_space") or "frame_px")
            self._applied += 1
            if not marks and not notes and not summary:
                self._marks = []
                self._notes = []
                self._summary = ""
                self._expiryByKey = {}
                self._cleared += 1
                return {
                    "applied": True,
                    "cleared": True,
                    "revision": max(0, self._revision),
                    "marks": 0,
                    "notes": 0,
                }
            self._trackExpiries(notes, nowSec)
            self._marks = [dict(mark) for mark in marks]
            self._notes = [dict(note) for note in notes]
            self._summary = summary
            return {
                "applied": True,
                "cleared": False,
                "revision": max(0, self._revision),
                "marks": len(self._marks),
                "notes": len(self._notes),
            }

    def prune(self, now: Any = None) -> bool:
        nowSec = self._now(now)
        with self._lock:
            if not self._notes:
                return False
            living: List[Dict[str, Any]] = []
            expired: List[Dict[str, Any]] = []
            for note in self._notes:
                ttl = note.get("ttlMs")
                if not _isNumber(ttl) or float(ttl) <= 0:
                    living.append(note)
                    continue
                key = _noteTtlKey(note)
                expiresAt = self._expiryByKey.get(key)
                if expiresAt is not None and nowSec >= expiresAt:
                    expired.append(note)
                    self._expiryByKey.pop(key, None)
                else:
                    living.append(note)
            if not expired:
                return False
            self._notes = living
            self._summary = _dropExpiredSummary(self._summary, expired)
            if not self._marks and not self._notes and not self._summary:
                self._expiryByKey = {}
            return True

    def snapshot(self, now: Any = None) -> Dict[str, Any]:
        self.prune(now)
        with self._lock:
            return {
                "marks": [dict(mark) for mark in self._marks],
                "notes": [dict(note) for note in self._notes],
                "summary": self._summary,
                "revision": max(0, self._revision),
                "coordinate_space": self._coordinateSpace,
            }

    def counters(self) -> Dict[str, int]:
        with self._lock:
            return {"applied": self._applied, "ignored": self._ignored, "cleared": self._cleared}


def buildRenderPlan(
    state: Mapping[str, Any],
    *,
    metadata: Optional[Mapping[str, Any]] = None,
    windowRect: Tuple[int, int, int, int] = (0, 0, 1920, 1080),
) -> Dict[str, Any]:
    """把覆盖层状态换算为窗口本地绘制计划（frame_px → 屏幕 → 窗口本地）。"""
    winX, winY, winW, winH = (int(windowRect[0]), int(windowRect[1]), int(windowRect[2]), int(windowRect[3]))
    meta = (
        metadata
        if isinstance(metadata, Mapping)
        and metadata.get("pixel_size")
        and metadata.get("screen_size")
        else None
    )
    scale = 1.0
    if meta is not None:
        try:
            candidate = float(meta.get("scale") or 1.0)
            if candidate > 0:
                scale = candidate
        except (TypeError, ValueError):
            scale = 1.0
    frameW, frameH = float(winW), float(winH)
    if meta is not None:
        try:
            frameW = float(meta["pixel_size"][0]) or frameW
            frameH = float(meta["pixel_size"][1]) or frameH
        except (TypeError, ValueError, IndexError, KeyError):
            frameW, frameH = float(winW), float(winH)

    def toLocal(px: Any, py: Any) -> Tuple[float, float]:
        fx = float(px) if _isNumber(px) else 0.0
        fy = float(py) if _isNumber(py) else 0.0
        if meta is not None:
            try:
                from neurova.computer_use import screenshot_px_to_screen_point

                sx, sy = screenshot_px_to_screen_point(fx, fy, dict(meta))
                return float(sx) - float(winX), float(sy) - float(winY)
            except Exception:  # noqa: BLE001 - 元数据畸形按恒等映射（与既有坐标链回退一致）
                logger.debug("HUD 坐标映射回退恒等", exc_info=True)
        return fx, fy

    marks: List[Dict[str, Any]] = []
    pointRadius = max(8.0, min(frameW, frameH) * 0.012) / scale
    for raw in state.get("marks") or []:
        if not isinstance(raw, Mapping):
            continue
        shape = str(raw.get("shape") or "")
        label = str(raw.get("label") or "")
        if shape == "point":
            lx, ly = toLocal(raw.get("x"), raw.get("y"))
            marks.append({"shape": "point", "x": lx, "y": ly, "radius": pointRadius, "label": label})
        elif shape == "box":
            lx, ly = toLocal(raw.get("x"), raw.get("y"))
            x2, y2 = toLocal(
                float(raw.get("x") or 0) + float(raw.get("width") or 0),
                float(raw.get("y") or 0) + float(raw.get("height") or 0),
            )
            marks.append({
                "shape": "box", "x": lx, "y": ly,
                "width": max(0.0, x2 - lx), "height": max(0.0, y2 - ly),
                "label": label,
            })
        elif shape == "circle":
            lx, ly = toLocal(raw.get("x"), raw.get("y"))
            radius = float(raw.get("radius") or 0) / scale
            marks.append({"shape": "circle", "x": lx, "y": ly, "radius": max(0.0, radius), "label": label})
        elif shape == "arrow":
            fx, fy = toLocal(raw.get("from_x"), raw.get("from_y"))
            tx, ty = toLocal(raw.get("to_x"), raw.get("to_y"))
            marks.append({
                "shape": "arrow", "from_x": fx, "from_y": fy,
                "to_x": tx, "to_y": ty, "label": label,
            })

    notes: List[Dict[str, Any]] = []
    space = str(state.get("coordinate_space") or "").strip()
    for index, raw in enumerate(state.get("notes") or []):
        if not isinstance(raw, Mapping):
            continue
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        color = str(raw.get("color") or "")
        positioned = (
            (not space or space == "frame_px")
            and _isNumber(raw.get("x"))
            and _isNumber(raw.get("y"))
        )
        if positioned:
            lx, ly = toLocal(raw.get("x"), raw.get("y"))
            left = min(max(lx, 0.0), max(0.0, float(winW) - 1.0))
            top = min(max(ly, 0.0), max(0.0, float(winH) - 1.0))
            notes.append({
                "text": text, "color": color, "positioned": True,
                "x": lx, "y": ly, "left": left, "top": top,
            })
        else:
            notes.append({
                "text": text, "color": color, "positioned": False,
                "left": 16.0, "top": 16.0 + index * 36.0,
            })

    try:
        revision = max(0, int(state.get("revision") or 0))
    except (TypeError, ValueError):
        revision = 0
    return {
        "window": {"origin": [winX, winY], "width": winW, "height": winH},
        "scale": scale,
        "metadata": meta is not None,
        "marks": marks,
        "notes": notes,
        "summary": str(state.get("summary") or "")[:_MAX_SUMMARY_CHARS],
        "revision": revision,
        "coordinate_space": space or "frame_px",
    }


# ── Win32 绑定（惰性 ctypes；仅在 Windows 构造）─────────────────────


def _win32ErrorText(code: Any) -> str:
    try:
        codeInt = int(code or 0)
    except (TypeError, ValueError):
        return f"win32_error_{code}"
    if codeInt == 0:
        return ""
    try:
        import ctypes

        text = str(ctypes.FormatError(codeInt)).strip()
        if text:
            return f"win32_error_{codeInt}: {text}"
    except Exception:  # noqa: BLE001 - 非 Windows/FormatError 不可用按错误码呈现
        logger.debug("FormatError 不可用: %s", codeInt)
    return f"win32_error_{codeInt}"


_WNDPROC_TYPE: Any = None
_WNDPROC_REF: Any = None
_WNDPROC_API: Any = None
_ROUTE_LOCK = threading.RLock()
_WINDOW_ROUTES: Dict[int, "NativeOverlayHud"] = {}


def _wndProcType(ctypes: Any, wintypes: Any) -> Any:
    global _WNDPROC_TYPE
    if _WNDPROC_TYPE is None:
        _WNDPROC_TYPE = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )
    return _WNDPROC_TYPE


def _sharedWndProc(api: Any) -> Any:
    """窗口类共用的 WNDPROC 分发器：按 hwnd 路由到对应 HUD 实例。

    窗口类按进程只注册一次，若把某个实例的回调写进 WNDCLASSEXW，后续实例的窗口
    会继续走第一个实例的回调（消息与状态错位）。因此类级回调统一按 hwnd 查路由表。
    """
    global _WNDPROC_REF, _WNDPROC_API
    if _WNDPROC_REF is None:
        _WNDPROC_API = api

        def _dispatch(hwnd: Any, msg: int, wparam: Any, lparam: Any) -> int:
            try:
                key = int(hwnd or 0)
                with _ROUTE_LOCK:
                    instance = _WINDOW_ROUTES.get(key)
                if instance is not None:
                    return int(instance._handleWindowMessage(hwnd, msg, wparam, lparam))
                if msg == WM_CLOSE:
                    return 0
                return int(
                    _WNDPROC_API.user32.DefWindowProcW(hwnd, msg, wparam, lparam)
                )
            except Exception:  # noqa: BLE001 - 回调异常不抛回 Win32
                return 0

        _WNDPROC_REF = api.WNDPROC(_dispatch)
    return _WNDPROC_REF


class _Win32Api:
    """Win32 user32/gdi32/kernel32 绑定（Windows 专用）。"""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("win32_only")
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.wintypes = wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", wintypes.BYTE * 32),
            ]

        WNDPROC = _wndProcType(ctypes, wintypes)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        self.RECT = RECT
        self.POINT = POINT
        self.PAINTSTRUCT = PAINTSTRUCT
        self.WNDPROC = WNDPROC
        self.WNDCLASSEXW = WNDCLASSEXW

        u = self.user32
        g = self.gdi32
        hwndT = wintypes.HWND
        u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        u.RegisterClassExW.restype = wintypes.ATOM
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            hwndT, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        u.CreateWindowExW.restype = hwndT
        u.DestroyWindow.argtypes = [hwndT]
        u.DestroyWindow.restype = wintypes.BOOL
        u.DefWindowProcW.argtypes = [hwndT, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), hwndT, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = wintypes.BOOL
        u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.TranslateMessage.restype = wintypes.BOOL
        u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.restype = ctypes.c_ssize_t
        u.PostMessageW.argtypes = [hwndT, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostMessageW.restype = wintypes.BOOL
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.PostQuitMessage.restype = None
        u.ShowWindow.argtypes = [hwndT, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        u.SetWindowPos.argtypes = [
            hwndT, hwndT, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        u.SetWindowPos.restype = wintypes.BOOL
        u.SetLayeredWindowAttributes.argtypes = [hwndT, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
        u.SetLayeredWindowAttributes.restype = wintypes.BOOL
        getLong = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)
        getLong.argtypes = [hwndT, ctypes.c_int]
        getLong.restype = ctypes.c_ssize_t
        u.GetWindowDisplayAffinity.argtypes = [hwndT, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowDisplayAffinity.restype = wintypes.BOOL
        u.SetWindowDisplayAffinity.argtypes = [hwndT, wintypes.DWORD]
        u.SetWindowDisplayAffinity.restype = wintypes.BOOL
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.GetClientRect.argtypes = [hwndT, ctypes.POINTER(RECT)]
        u.GetClientRect.restype = wintypes.BOOL
        u.GetWindowRect.argtypes = [hwndT, ctypes.POINTER(RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        u.BeginPaint.argtypes = [hwndT, ctypes.POINTER(PAINTSTRUCT)]
        u.BeginPaint.restype = wintypes.HDC
        u.EndPaint.argtypes = [hwndT, ctypes.POINTER(PAINTSTRUCT)]
        u.EndPaint.restype = wintypes.BOOL
        u.InvalidateRect.argtypes = [hwndT, ctypes.POINTER(RECT), wintypes.BOOL]
        u.InvalidateRect.restype = wintypes.BOOL
        u.UpdateWindow.argtypes = [hwndT]
        u.UpdateWindow.restype = wintypes.BOOL
        u.SetTimer.argtypes = [hwndT, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        u.SetTimer.restype = ctypes.c_size_t
        u.KillTimer.argtypes = [hwndT, ctypes.c_size_t]
        u.KillTimer.restype = wintypes.BOOL
        u.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        u.LoadCursorW.restype = wintypes.HANDLE
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowW.restype = hwndT
        u.IsWindow.argtypes = [hwndT]
        u.IsWindow.restype = wintypes.BOOL
        u.IsWindowVisible.argtypes = [hwndT]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(RECT), wintypes.HBRUSH]
        u.FillRect.restype = ctypes.c_int
        u.DrawTextW.argtypes = [
            wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(RECT), wintypes.UINT,
        ]
        u.DrawTextW.restype = ctypes.c_int

        g.CreateSolidBrush.argtypes = [wintypes.DWORD]
        g.CreateSolidBrush.restype = wintypes.HBRUSH
        g.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        g.CreatePen.restype = wintypes.HANDLE
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
        g.SelectObject.restype = wintypes.HANDLE
        g.DeleteObject.argtypes = [wintypes.HANDLE]
        g.DeleteObject.restype = wintypes.BOOL
        g.GetStockObject.argtypes = [ctypes.c_int]
        g.GetStockObject.restype = wintypes.HANDLE
        g.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        g.SetBkMode.restype = ctypes.c_int
        g.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
        g.SetTextColor.restype = wintypes.DWORD
        g.SetBkColor.argtypes = [wintypes.HDC, wintypes.DWORD]
        g.SetBkColor.restype = wintypes.DWORD
        g.Rectangle.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        g.Rectangle.restype = wintypes.BOOL
        g.Ellipse.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        g.Ellipse.restype = wintypes.BOOL
        g.RoundRect.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int,
        ]
        g.RoundRect.restype = wintypes.BOOL
        g.MoveToEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.POINTER(POINT)]
        g.MoveToEx.restype = wintypes.BOOL
        g.LineTo.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g.LineTo.restype = wintypes.BOOL
        g.Polygon.argtypes = [wintypes.HDC, ctypes.POINTER(POINT), ctypes.c_int]
        g.Polygon.restype = wintypes.BOOL
        g.CreateFontW.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
        ]
        g.CreateFontW.restype = wintypes.HANDLE
        self.kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self.kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self.hinstance = self.kernel32.GetModuleHandleW(None)

    def getExStyle(self, hwnd: int) -> int:
        getLong = getattr(self.user32, "GetWindowLongPtrW", self.user32.GetWindowLongW)
        value = getLong(self.wintypes.HWND(int(hwnd)), GWL_EXSTYLE)
        return int(value or 0) & 0xFFFFFFFF

    def getWindowDisplayAffinity(self, hwnd: int) -> Tuple[bool, int, int]:
        dw = self.wintypes.DWORD(0)
        ok = bool(
            self.user32.GetWindowDisplayAffinity(self.wintypes.HWND(int(hwnd)), self.ctypes.byref(dw))
        )
        err = int(self.ctypes.get_last_error()) if not ok else 0
        return ok, int(dw.value), err

    def setWindowDisplayAffinity(self, hwnd: int, value: int) -> Tuple[bool, int]:
        ok = bool(
            self.user32.SetWindowDisplayAffinity(
                self.wintypes.HWND(int(hwnd)), self.wintypes.DWORD(int(value))
            )
        )
        err = int(self.ctypes.get_last_error()) if not ok else 0
        return ok, err


def readWindowStyles(hwnd: int, *, api: Any = None) -> Dict[str, Any]:
    """读回窗口扩展样式并派生 click-through 判据。"""
    client = api or _Win32Api()
    exStyle = int(client.getExStyle(int(hwnd)) or 0)
    return {
        "ex_style": exStyle,
        "layered": bool(exStyle & WS_EX_LAYERED),
        "transparent": bool(exStyle & WS_EX_TRANSPARENT),
        "toolwindow": bool(exStyle & WS_EX_TOOLWINDOW),
        "topmost": bool(exStyle & WS_EX_TOPMOST),
        "noactivate": bool(exStyle & WS_EX_NOACTIVATE),
        "click_through": bool(
            (exStyle & (WS_EX_LAYERED | WS_EX_TRANSPARENT)) == (WS_EX_LAYERED | WS_EX_TRANSPARENT)
        ),
    }


def readDisplayAffinity(hwnd: int, *, api: Any = None) -> Dict[str, Any]:
    """读回窗口 display affinity（截图外状态）。"""
    client = api or _Win32Api()
    ok, value, err = client.getWindowDisplayAffinity(int(hwnd))
    if ok and value == WDA_EXCLUDEFROMCAPTURE:
        mode, excluded, fallback = "excluded_from_capture", True, False
    elif ok and value == WDA_MONITOR:
        mode, excluded, fallback = "monitor_fallback", False, True
    else:
        mode, excluded, fallback = "none", False, False
    return {
        "ok": bool(ok),
        "requested": WDA_EXCLUDEFROMCAPTURE,
        "affinity": int(value) if ok else 0,
        "mode": mode,
        "excluded_from_capture": excluded,
        "fallback": fallback,
        "error": "" if ok else _win32ErrorText(err),
    }


def applyDisplayAffinity(hwnd: int, *, api: Any = None) -> Dict[str, Any]:
    """设置截图外并读回校验；不可用时依次降级 WDA_MONITOR → none 并如实暴露。"""
    client = api or _Win32Api()
    target = int(hwnd)
    setOk, setErr = client.setWindowDisplayAffinity(target, WDA_EXCLUDEFROMCAPTURE)
    readOk, readValue, readErr = client.getWindowDisplayAffinity(target)
    if setOk and readOk and readValue == WDA_EXCLUDEFROMCAPTURE:
        return {
            "ok": True,
            "requested": WDA_EXCLUDEFROMCAPTURE,
            "affinity": int(readValue),
            "mode": "excluded_from_capture",
            "excluded_from_capture": True,
            "fallback": False,
            "error": "",
        }
    if not setOk:
        firstError = _win32ErrorText(setErr) or f"win32_error_{setErr}"
    elif not readOk:
        firstError = f"readback_failed: {_win32ErrorText(readErr)}"
    else:
        firstError = f"readback_mismatch: {readValue}"
    setOk2, setErr2 = client.setWindowDisplayAffinity(target, WDA_MONITOR)
    readOk2, readValue2, readErr2 = client.getWindowDisplayAffinity(target)
    if setOk2 and readOk2 and readValue2 == WDA_MONITOR:
        return {
            "ok": True,
            "requested": WDA_EXCLUDEFROMCAPTURE,
            "affinity": int(readValue2),
            "mode": "monitor_fallback",
            "excluded_from_capture": False,
            "fallback": True,
            "error": f"excluded_from_capture_failed: {firstError}",
        }
    if not setOk2:
        secondError = _win32ErrorText(setErr2) or f"win32_error_{setErr2}"
    elif not readOk2:
        secondError = f"readback_failed: {_win32ErrorText(readErr2)}"
    else:
        secondError = f"readback_mismatch: {readValue2}"
    return {
        "ok": False,
        "requested": WDA_EXCLUDEFROMCAPTURE,
        "affinity": int(readValue2) if readOk2 else 0,
        "mode": "none",
        "excluded_from_capture": False,
        "fallback": False,
        "error": f"display_affinity_unavailable: {firstError}; fallback_failed: {secondError}",
    }


def findHudWindow(title: Optional[str] = None, *, api: Any = None) -> int:
    """按窗口类名（及可选标题）查找原生 HUD 窗口句柄；无则 0。"""
    try:
        client = api or _Win32Api()
    except OSError:
        return 0
    hwnd = client.user32.FindWindowW(HUD_WINDOW_CLASS, title)
    return int(hwnd or 0)


class NativeOverlayHud:
    """Windows 原生覆盖层窗口（独立消息线程；失败如实进状态，不抛给调用方）。"""

    def __init__(
        self,
        *,
        screenMetadata: Optional[Mapping[str, Any]] = None,
        windowTitle: Optional[str] = None,
        clock: Any = None,
    ) -> None:
        self._metadata = dict(screenMetadata) if isinstance(screenMetadata, Mapping) else None
        self._title = str(windowTitle or HUD_DEFAULT_TITLE)
        self._model = HudOverlayModel(clock=clock)
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._hwnd = 0
        self._api: Any = None
        self._wndProc: Any = None
        self._fonts: Dict[str, Any] = {}
        self._paintCount = 0
        self._lastPaint: Dict[str, Any] = {}
        self._errors: List[str] = []
        self._lastError = ""
        self._reason = ""
        self._affinity: Dict[str, Any] = {}
        self._styles: Dict[str, Any] = {}
        self._windowRect = (0, 0, 0, 0)
        self._appliedCount = 0
        self._ignoredCount = 0
        self._lastApply: Dict[str, Any] = {}
        self._startedAt = 0.0

    # ── 生命周期 ──────────────────────────────────────────────────
    def start(self, timeout: float = 5.0) -> Dict[str, Any]:
        if not _platformSupported():
            with self._lock:
                self._reason = "platform_unsupported"
                self._lastError = ""
            return self.status()
        with self._lock:
            if self._running:
                return self.status()
            self._errors = []
            self._lastError = ""
            self._reason = ""
            self._ready.clear()
        self._thread = threading.Thread(
            target=self._threadMain, name="NeurovaNativeHud", daemon=True
        )
        self._thread.start()
        self._ready.wait(max(0.1, float(timeout or 5.0)))
        with self._lock:
            if not self._ready.is_set() and not self._lastError:
                self._lastError = "start_timeout"
                self._errors.append(self._lastError)
        return self.status()

    def stop(self, timeout: float = 3.0, reason: str = "stopped") -> Dict[str, Any]:
        with self._lock:
            self._reason = str(reason or "stopped")
            hwnd = int(self._hwnd or 0)
            thread = self._thread
            api = self._api
        if thread is not None and thread.is_alive():
            if hwnd and api is not None:
                try:
                    api.user32.PostMessageW(
                        api.wintypes.HWND(hwnd), WM_CLOSE, 0, 0
                    )
                except Exception as exc:  # noqa: BLE001 - 关闭投递失败记状态，不抛
                    self._recordError(f"close_post_failed: {type(exc).__name__}: {exc}")
            thread.join(max(0.1, float(timeout or 3.0)))
        with self._lock:
            if thread is not None and thread.is_alive():
                self._errors.append("stop_timeout")
                self._lastError = "stop_timeout"
            else:
                self._running = False
                self._hwnd = 0
        return self.status()

    def applyState(self, rawState: Any) -> Dict[str, Any]:
        outcome = self._model.apply(rawState)
        with self._lock:
            if outcome.get("applied"):
                self._appliedCount += 1
            else:
                self._ignoredCount += 1
            self._lastApply = dict(outcome)
            running = self._running
            hwnd = int(self._hwnd or 0)
        if running and hwnd:
            try:
                api = self._api
                if api is not None:
                    api.user32.PostMessageW(api.wintypes.HWND(hwnd), WM_APP_REFRESH, 0, 0)
            except Exception as exc:  # noqa: BLE001 - 重绘投递失败记状态，不抛
                self._recordError(f"refresh_post_failed: {type(exc).__name__}: {exc}")
        return outcome

    def status(self) -> Dict[str, Any]:
        with self._lock:
            running = bool(self._running)
            hwnd = int(self._hwnd or 0)
            reason = self._reason
            lastError = self._lastError
            errors = list(self._errors)
            metadata = dict(self._metadata) if self._metadata else None
            windowRect = self._windowRect
            appliedCount = self._appliedCount
            ignoredCount = self._ignoredCount
            lastApply = dict(self._lastApply)
            lastPaint = dict(self._lastPaint)
            paintCount = self._paintCount
            affinity = dict(self._affinity)
            styles = dict(self._styles)
        pruned = self._model.prune()
        state = _redactOverlayState(self._model.snapshot())
        if pruned and running and hwnd:
            self._requestRepaint(hwnd)
        windowInfo: Dict[str, Any] = {
            "class": HUD_WINDOW_CLASS,
            "title": self._title,
            "visible": False,
            "rect": {},
        }
        if running and hwnd:
            try:
                api = self._api
                if api is not None:
                    styles = readWindowStyles(hwnd, api=api)
                    affinity = readDisplayAffinity(hwnd, api=api)
                    rect = api.RECT()
                    if api.user32.GetWindowRect(
                        api.wintypes.HWND(hwnd), api.ctypes.byref(rect)
                    ):
                        windowInfo["rect"] = {
                            "left": int(rect.left),
                            "top": int(rect.top),
                            "right": int(rect.right),
                            "bottom": int(rect.bottom),
                        }
                    windowInfo["visible"] = bool(
                        api.user32.IsWindowVisible(api.wintypes.HWND(hwnd))
                    )
            except Exception as exc:  # noqa: BLE001 - 状态读回失败如实进 errors
                errors.append(f"status_read_failed: {type(exc).__name__}: {exc}")
        if running:
            statusReason = ""
        else:
            statusReason = reason or ("start_failed" if lastError else "")
        render = {
            "paint_count": paintCount,
            "revision": int(lastPaint.get("revision") or 0),
            "marks": int(lastPaint.get("marks") or 0),
            "notes": int(lastPaint.get("notes") or 0),
            "note_lens": list(lastPaint.get("note_lens") or []),
            "note_hashes": list(lastPaint.get("note_hashes") or []),
            "summary_len": int(lastPaint.get("summary_len") or 0),
            "summary_sha256": str(lastPaint.get("summary_sha256") or ""),
            "coordinate_space": str(lastPaint.get("coordinate_space") or ""),
            "last_paint_at": float(lastPaint.get("at") or 0.0),
        }
        scale = 1.0
        if metadata is not None:
            try:
                candidate = float(metadata.get("scale") or 1.0)
                if candidate > 0:
                    scale = candidate
            except (TypeError, ValueError):
                scale = 1.0
        return {
            "available": _platformSupported(),
            "platform": sys.platform,
            "running": running,
            "reason": statusReason,
            "error": lastError or (errors[-1] if errors else ""),
            "errors": errors,
            "hwnd": hwnd,
            "window": windowInfo,
            "styles": styles,
            "display_affinity": affinity,
            "coordinate": {
                "metadata_available": metadata is not None,
                "scale": scale,
                "window_origin": [int(windowRect[0]), int(windowRect[1])],
                "window_size": [int(windowRect[2]), int(windowRect[3])],
            },
            "state": state,
            "render": render,
            "applied": appliedCount,
            "ignored": ignoredCount,
            "last_apply": lastApply,
        }

    # ── 窗口线程 ──────────────────────────────────────────────────
    def _recordError(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        with self._lock:
            self._lastError = text
            self._errors.append(text)
            if len(self._errors) > 32:
                self._errors = self._errors[-32:]
        logger.warning("原生 HUD 错误：%s", text)

    def _threadMain(self) -> None:
        try:
            api = _Win32Api()
        except Exception as exc:  # noqa: BLE001 - Win32 不可用如实进状态
            self._recordError(f"win32_unavailable: {type(exc).__name__}: {exc}")
            self._ready.set()
            return
        self._api = api
        hwnd = 0
        try:
            self._wndProc = _sharedWndProc(api)
            self._registerWindowClass(api)
            metrics = self._virtualScreenMetrics(api)
            if metrics is None:
                self._recordError("screen_metrics_unavailable")
                return
            originX, originY, width, height = metrics
            self._windowRect = (originX, originY, width, height)
            hwnd = int(
                api.user32.CreateWindowExW(
                    HUD_EX_STYLE,
                    HUD_WINDOW_CLASS,
                    self._title,
                    WS_POPUP,
                    originX,
                    originY,
                    width,
                    height,
                    None,
                    None,
                    api.hinstance,
                    None,
                )
                or 0
            )
            if not hwnd:
                err = int(api.ctypes.get_last_error())
                self._recordError(
                    f"window_create_failed: {_win32ErrorText(err) or f'win32_error_{err}'}"
                )
                return
            with _ROUTE_LOCK:
                _WINDOW_ROUTES[int(hwnd)] = self
            with self._lock:
                self._hwnd = hwnd
            if not api.user32.SetLayeredWindowAttributes(
                api.wintypes.HWND(hwnd), HUD_COLOR_KEY, 0, LWA_COLORKEY
            ):
                err = int(api.ctypes.get_last_error())
                self._errors.append(
                    f"layered_attributes_failed: {_win32ErrorText(err) or f'win32_error_{err}'}"
                )
            affinity = applyDisplayAffinity(hwnd, api=api)
            styles = readWindowStyles(hwnd, api=api)
            with self._lock:
                self._affinity = affinity
                self._styles = styles
            if not styles.get("click_through"):
                self._errors.append("click_through_style_missing")
            if not affinity.get("ok"):
                self._errors.append(str(affinity.get("error") or "display_affinity_unavailable"))
            self._createFonts(api)
            api.user32.ShowWindow(api.wintypes.HWND(hwnd), SW_SHOWNOACTIVATE)
            api.user32.SetWindowPos(
                api.wintypes.HWND(hwnd),
                api.wintypes.HWND(HWND_TOPMOST),
                originX,
                originY,
                width,
                height,
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            api.user32.SetTimer(api.wintypes.HWND(hwnd), HUD_TIMER_ID, HUD_TIMER_MS, None)
            with self._lock:
                self._running = True
                self._startedAt = time.time()
            self._ready.set()
            self._messageLoop(api)
        except Exception as exc:  # noqa: BLE001 - 线程级异常如实进状态，不拖垮调用方
            self._recordError(f"hud_thread_failed: {type(exc).__name__}: {exc}")
        finally:
            self._cleanupThread(api, hwnd)
            self._ready.set()

    def _cleanupThread(self, api: Any, hwnd: int) -> None:
        with self._lock:
            self._running = False
            self._hwnd = 0
        if api is not None:
            try:
                if hwnd:
                    api.user32.KillTimer(api.wintypes.HWND(int(hwnd)), HUD_TIMER_ID)
                    if api.user32.IsWindow(api.wintypes.HWND(int(hwnd))):
                        api.user32.DestroyWindow(api.wintypes.HWND(int(hwnd)))
                for font in list(self._fonts.values()):
                    if font:
                        api.gdi32.DeleteObject(font)
            except Exception as exc:  # noqa: BLE001 - 清理失败记状态，不抛
                self._recordError(f"cleanup_failed: {type(exc).__name__}: {exc}")
            if hwnd:
                with _ROUTE_LOCK:
                    _WINDOW_ROUTES.pop(int(hwnd), None)
        self._fonts = {}

    def _registerWindowClass(self, api: Any) -> None:
        u = api.user32
        c = api.ctypes
        wc = api.WNDCLASSEXW()
        wc.cbSize = c.sizeof(api.WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = self._wndProc
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = api.hinstance
        wc.hIcon = None
        wc.hCursor = None
        wc.hbrBackground = None
        wc.lpszMenuName = None
        wc.lpszClassName = HUD_WINDOW_CLASS
        wc.hIconSm = None
        atom = u.RegisterClassExW(c.byref(wc))
        if not atom:
            err = int(c.get_last_error())
            if err != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                raise OSError(
                    f"register_class_failed: {_win32ErrorText(err) or f'win32_error_{err}'}"
                )

    def _virtualScreenMetrics(self, api: Any) -> Optional[Tuple[int, int, int, int]]:
        try:
            u = api.user32
            x = int(u.GetSystemMetrics(76))
            y = int(u.GetSystemMetrics(77))
            width = int(u.GetSystemMetrics(78))
            height = int(u.GetSystemMetrics(79))
            if width > 0 and height > 0:
                return x, y, width, height
        except Exception as exc:  # noqa: BLE001 - 度量失败按元数据兜底
            self._recordError(f"screen_metrics_failed: {type(exc).__name__}: {exc}")
        if self._metadata:
            try:
                size = self._metadata.get("screen_size") or (0, 0)
                origin = self._metadata.get("virtual_origin") or (0, 0)
                if int(size[0]) > 0 and int(size[1]) > 0:
                    return int(origin[0]), int(origin[1]), int(size[0]), int(size[1])
            except Exception as exc:  # noqa: BLE001 - 元数据畸形按不可用
                self._recordError(f"metadata_metrics_failed: {type(exc).__name__}: {exc}")
        return None

    def _messageLoop(self, api: Any) -> None:
        msg = api.wintypes.MSG()
        while True:
            ret = int(api.user32.GetMessageW(api.ctypes.byref(msg), None, 0, 0))
            if ret == 0:
                break
            if ret == -1:
                err = int(api.ctypes.get_last_error())
                self._recordError(
                    f"message_loop_error: {_win32ErrorText(err) or f'win32_error_{err}'}"
                )
                break
            api.user32.TranslateMessage(api.ctypes.byref(msg))
            api.user32.DispatchMessageW(api.ctypes.byref(msg))

    def _handleWindowMessage(self, hwnd: Any, msg: int, wparam: Any, lparam: Any) -> int:
        try:
            api = self._api
            if msg == WM_PAINT:
                self._paintWindow(int(hwnd))
                return 0
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_TIMER:
                if self._model.prune():
                    self._requestRepaint(int(hwnd))
                return 0
            if msg == WM_APP_REFRESH:
                if api is not None:
                    api.user32.InvalidateRect(api.wintypes.HWND(int(hwnd)), None, True)
                    api.user32.UpdateWindow(api.wintypes.HWND(int(hwnd)))
                return 0
            if msg == WM_CLOSE:
                if api is not None:
                    api.user32.DestroyWindow(api.wintypes.HWND(int(hwnd)))
                return 0
            if msg == WM_DESTROY:
                if api is not None:
                    api.user32.KillTimer(api.wintypes.HWND(int(hwnd)), HUD_TIMER_ID)
                    api.user32.PostQuitMessage(0)
                return 0
            if api is not None:
                return int(
                    api.user32.DefWindowProcW(
                        api.wintypes.HWND(int(hwnd)), msg, wparam, lparam
                    )
                )
            return 0
        except Exception as exc:  # noqa: BLE001 - 窗口过程异常记状态，不抛回 Win32
            self._recordError(f"wndproc_failed: {type(exc).__name__}: {exc}")
            return 0

    def _requestRepaint(self, hwnd: int) -> None:
        api = self._api
        if api is None:
            return
        api.user32.PostMessageW(api.wintypes.HWND(int(hwnd)), WM_APP_REFRESH, 0, 0)

    # ── 绘制 ──────────────────────────────────────────────────────
    def _createFonts(self, api: Any) -> None:
        try:
            noteFont = api.gdi32.CreateFontW(
                -16, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 3, 0, "Microsoft YaHei UI"
            )
            smallFont = api.gdi32.CreateFontW(
                -14, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 3, 0, "Microsoft YaHei UI"
            )
            self._fonts = {"note": noteFont, "small": smallFont}
        except Exception as exc:  # noqa: BLE001 - 字体创建失败退默认字体
            self._recordError(f"font_create_failed: {type(exc).__name__}: {exc}")

    def _paintWindow(self, hwnd: int) -> None:
        api = self._api
        if api is None:
            return
        ps = api.PAINTSTRUCT()
        hdc = api.user32.BeginPaint(api.wintypes.HWND(int(hwnd)), api.ctypes.byref(ps))
        if not hdc:
            return
        try:
            _winX, _winY, winW, winH = self._windowRect
            rect = api.RECT(0, 0, int(winW), int(winH))
            bg = api.gdi32.CreateSolidBrush(HUD_COLOR_KEY)
            if bg:
                api.user32.FillRect(hdc, api.ctypes.byref(rect), bg)
                api.gdi32.DeleteObject(bg)
            state = self._model.snapshot(now=self._nowSeconds())
            plan = buildRenderPlan(state, metadata=self._metadata, windowRect=self._windowRect)
            self._drawPlan(api, hdc, plan, int(winW), int(winH))
            noteTexts = [str(note.get("text") or "") for note in plan["notes"]]
            summaryText = str(plan.get("summary") or "")
            with self._lock:
                self._paintCount += 1
                self._lastPaint = {
                    "revision": int(state.get("revision") or 0),
                    "marks": len(plan["marks"]),
                    "notes": len(plan["notes"]),
                    "note_lens": [len(text) for text in noteTexts],
                    "note_hashes": [_sha256Text(text) for text in noteTexts],
                    "summary_len": len(summaryText),
                    "summary_sha256": _sha256Text(summaryText) if summaryText else "",
                    "coordinate_space": state.get("coordinate_space") or "",
                    "at": time.time(),
                }
        finally:
            api.user32.EndPaint(api.wintypes.HWND(int(hwnd)), api.ctypes.byref(ps))

    def _nowSeconds(self) -> float:
        try:
            return float(self._clock())
        except Exception as exc:  # noqa: BLE001 - 时钟异常按当前时刻
            logger.debug("HUD 绘制时钟读取失败: %s", type(exc).__name__)
            return time.monotonic()

    def _drawPlan(self, api: Any, hdc: Any, plan: Mapping[str, Any], winW: int, winH: int) -> None:
        g = api.gdi32
        markColor = _rgbToColorRef(MARK_RGB)
        pen = g.CreatePen(0, 3, markColor)
        solidBrush = g.CreateSolidBrush(markColor)
        hollowBrush = g.GetStockObject(5)  # NULL_BRUSH
        oldPen = g.SelectObject(hdc, pen) if pen else None
        oldBrush = None
        try:
            for mark in plan.get("marks") or []:
                shape = str(mark.get("shape") or "")
                if shape == "point":
                    if solidBrush:
                        oldBrush = g.SelectObject(hdc, solidBrush)
                    radius = max(4.0, float(mark.get("radius") or 8.0))
                    g.Ellipse(
                        hdc,
                        int(float(mark["x"]) - radius),
                        int(float(mark["y"]) - radius),
                        int(float(mark["x"]) + radius),
                        int(float(mark["y"]) + radius),
                    )
                elif shape == "box":
                    if hollowBrush:
                        oldBrush = g.SelectObject(hdc, hollowBrush)
                    g.Rectangle(
                        hdc,
                        int(float(mark["x"])),
                        int(float(mark["y"])),
                        int(float(mark["x"]) + float(mark["width"])),
                        int(float(mark["y"]) + float(mark["height"])),
                    )
                elif shape == "circle":
                    if hollowBrush:
                        oldBrush = g.SelectObject(hdc, hollowBrush)
                    radius = max(1.0, float(mark.get("radius") or 1.0))
                    g.Ellipse(
                        hdc,
                        int(float(mark["x"]) - radius),
                        int(float(mark["y"]) - radius),
                        int(float(mark["x"]) + radius),
                        int(float(mark["y"]) + radius),
                    )
                elif shape == "arrow":
                    if hollowBrush:
                        oldBrush = g.SelectObject(hdc, hollowBrush)
                    fx = int(float(mark["from_x"]))
                    fy = int(float(mark["from_y"]))
                    tx = int(float(mark["to_x"]))
                    ty = int(float(mark["to_y"]))
                    g.MoveToEx(hdc, fx, fy, None)
                    g.LineTo(hdc, tx, ty)
                    if solidBrush:
                        oldBrush = g.SelectObject(hdc, solidBrush)
                    self._drawArrowHead(api, hdc, fx, fy, tx, ty)
        finally:
            if oldBrush:
                g.SelectObject(hdc, oldBrush)
            if oldPen:
                g.SelectObject(hdc, oldPen)
            if solidBrush:
                g.DeleteObject(solidBrush)
            if pen:
                g.DeleteObject(pen)

        for mark in plan.get("marks") or []:
            label = str(mark.get("label") or "").strip()
            if not label:
                continue
            ax, ay = self._markAnchor(mark)
            self._drawTextBox(
                api, hdc, label, int(ax) + 12, int(ay) + 12, winW, winH,
                font="small", textRgb=LABEL_TEXT_RGB, bgRgb=LABEL_BG_RGB,
                borderRgb=MARK_RGB, maxWidth=240,
            )

        for note in plan.get("notes") or []:
            parsed = parseHexColor(note.get("color"))
            textRgb = parsed or NOTE_DEFAULT_TEXT_RGB
            borderRgb = parsed or NOTE_DEFAULT_BORDER_RGB
            self._drawTextBox(
                api, hdc, str(note.get("text") or ""),
                int(float(note.get("left") or 0)), int(float(note.get("top") or 0)),
                winW, winH, font="note", textRgb=textRgb, bgRgb=NOTE_BG_RGB,
                borderRgb=borderRgb, maxWidth=min(360, max(80, winW - 32)),
            )

        summary = str(plan.get("summary") or "").strip()
        if summary:
            self._drawTextBox(
                api, hdc, summary, 16, max(16, winH - 96), winW, winH,
                font="small", textRgb=SUMMARY_TEXT_RGB, bgRgb=SUMMARY_BG_RGB,
                borderRgb=SUMMARY_BORDER_RGB, maxWidth=min(720, max(120, winW - 32)),
                anchorBottom=True,
            )

    @staticmethod
    def _markAnchor(mark: Mapping[str, Any]) -> Tuple[float, float]:
        if mark.get("shape") == "arrow":
            return float(mark.get("to_x") or 0), float(mark.get("to_y") or 0)
        return float(mark.get("x") or 0), float(mark.get("y") or 0)

    def _drawArrowHead(self, api: Any, hdc: Any, fx: int, fy: int, tx: int, ty: int) -> None:
        angle = math.atan2(float(ty - fy), float(tx - fx))
        size = 12.0
        p1 = (
            int(tx - size * math.cos(angle - 0.45)),
            int(ty - size * math.sin(angle - 0.45)),
        )
        p2 = (
            int(tx - size * math.cos(angle + 0.45)),
            int(ty - size * math.sin(angle + 0.45)),
        )
        points = (api.POINT * 3)((tx, ty), p1, p2)
        api.gdi32.Polygon(hdc, points, 3)

    def _drawTextBox(
        self,
        api: Any,
        hdc: Any,
        text: str,
        left: int,
        top: int,
        winW: int,
        winH: int,
        *,
        font: str,
        textRgb: Tuple[int, int, int],
        bgRgb: Tuple[int, int, int],
        borderRgb: Tuple[int, int, int],
        maxWidth: int,
        anchorBottom: bool = False,
    ) -> None:
        if not text:
            return
        g = api.gdi32
        c = api.ctypes
        fontHandle = self._fonts.get(font) or self._fonts.get("note")
        oldFont = g.SelectObject(hdc, fontHandle) if fontHandle else None
        try:
            pad = 8
            safeLeft = max(4, min(int(left), max(4, int(winW) - 48)))
            measureWidth = max(40, min(int(maxWidth), max(40, int(winW) - safeLeft - pad * 2)))
            measure = api.RECT(0, 0, int(measureWidth), 0)
            flags = DT_LEFT | DT_TOP | DT_WORDBREAK | DT_NOPREFIX
            api.user32.DrawTextW(hdc, text, -1, c.byref(measure), flags | DT_CALCRECT)
            boxW = min(max(24, int(winW) - 8), max(24, int(measure.right - measure.left) + pad * 2))
            boxH = min(max(24, int(winH) - 8), max(24, int(measure.bottom - measure.top) + pad * 2))
            x = max(4, min(safeLeft, max(4, int(winW) - boxW - 4)))
            if anchorBottom:
                y = max(4, int(winH) - boxH - 16)
            else:
                y = max(4, min(int(top), max(4, int(winH) - boxH - 4)))
            bg = g.CreateSolidBrush(_rgbToColorRef(bgRgb))
            border = g.CreatePen(0, 2, _rgbToColorRef(borderRgb))
            oldBrush = g.SelectObject(hdc, bg) if bg else None
            oldPen = g.SelectObject(hdc, border) if border else None
            try:
                g.RoundRect(hdc, x, y, x + boxW, y + boxH, 10, 10)
            finally:
                if oldPen:
                    g.SelectObject(hdc, oldPen)
                if oldBrush:
                    g.SelectObject(hdc, oldBrush)
                if border:
                    g.DeleteObject(border)
                if bg:
                    g.DeleteObject(bg)
            g.SetBkMode(hdc, 1)  # TRANSPARENT
            g.SetTextColor(hdc, _rgbToColorRef(textRgb))
            textRect = api.RECT(x + pad, y + pad, x + boxW - pad, y + boxH - pad)
            api.user32.DrawTextW(hdc, text, -1, c.byref(textRect), flags)
        finally:
            if oldFont:
                g.SelectObject(hdc, oldFont)


# ── 监督装配：会话级 HUD 注册表 + 状态读面 ─────────────────────────


_LOCK = threading.RLock()
_HUDS: Dict[tuple, NativeOverlayHud] = {}
_LAST_STATUS: Dict[tuple, Dict[str, Any]] = {}


def _scopeKey(scope: Any) -> tuple:
    return (
        str(getattr(scope, "tenantId", "") or ""),
        str(getattr(scope, "sessionKey", "") or ""),
    )


def _baseStatus(sessionKey: str = "") -> Dict[str, Any]:
    return {
        **_configFields(),
        "available": _platformSupported(),
        "platform": sys.platform,
        "session_key": sessionKey,
    }


def startNativeHud(
    scope: Any,
    *,
    manager: Any = None,
    screenMetadata: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """按开关为实时会话启动原生 HUD；失败如实进状态读面，不抛给实时会话。"""
    if not hasattr(scope, "tenantId") or not hasattr(scope, "sessionKey"):
        raise TypeError("startNativeHud 只接受 SessionScope(tenantId, sessionKey)")
    key = _scopeKey(scope)
    base = _baseStatus(key[1])
    with _LOCK:
        existing = _HUDS.get(key)
    if existing is not None:
        try:
            current = existing.status()
        except Exception as exc:  # noqa: BLE001 - 既有 HUD 状态读取失败按回收处理
            current = {"running": False, "error": f"hud_status_failed: {type(exc).__name__}"}
        if current.get("running"):
            return {**base, **current, "session_key": key[1], "reason": ""}
        with _LOCK:
            if _HUDS.get(key) is existing:
                _HUDS.pop(key, None)
    if not base["enabled"]:
        status = {
            **base,
            "running": False,
            "reason": "disabled",
            "error": "",
            "errors": [],
        }
        with _LOCK:
            _LAST_STATUS[key] = status
        return status
    if not _platformSupported():
        status = {
            **base,
            "available": False,
            "running": False,
            "reason": "platform_unsupported",
            "error": "",
            "errors": [],
        }
        with _LOCK:
            _LAST_STATUS[key] = status
        return status
    metadata = dict(screenMetadata) if isinstance(screenMetadata, Mapping) else None
    if metadata is None and manager is not None:
        reader = getattr(manager, "screen_metadata", None)
        if callable(reader):
            try:
                got = reader()
                if isinstance(got, Mapping):
                    metadata = dict(got)
            except Exception as exc:  # noqa: BLE001 - 元数据读取失败按恒等坐标回退
                logger.debug("读取屏幕元数据失败（HUD 坐标按恒等回退）: %s", type(exc).__name__)
    hud: Optional[NativeOverlayHud] = None
    try:
        hud = NativeOverlayHud(screenMetadata=metadata)
        status = dict(hud.start(timeout=5.0) or {})
    except Exception as exc:  # noqa: BLE001 - HUD 启动失败如实进状态，不拖垮会话
        status = {
            "available": True,
            "platform": sys.platform,
            "running": False,
            "reason": "start_failed",
            "error": f"hud_start_failed: {type(exc).__name__}: {exc}",
            "errors": [f"hud_start_failed: {type(exc).__name__}: {exc}"],
        }
    if hud is not None and status.get("running"):
        with _LOCK:
            _HUDS[key] = hud
            _LAST_STATUS.pop(key, None)
        return {**base, **status, "session_key": key[1], "reason": ""}
    if hud is not None:
        try:
            hud.stop(timeout=1.0, reason="start_failed")
        except Exception as exc:  # noqa: BLE001 - 回收失败记日志，不抛
            logger.debug("回收启动失败的 HUD 异常: %s", type(exc).__name__)
    if not status.get("reason"):
        status["reason"] = "start_failed"
    merged = {**base, **status, "session_key": key[1]}
    with _LOCK:
        _LAST_STATUS[key] = dict(merged)
    return merged


def applyNativeHudOverlay(scope: Any, overlayState: Any) -> Dict[str, Any]:
    """把既有 overlay 状态（五键单源）喂给该会话的原生 HUD；未运行如实回报。"""
    key = _scopeKey(scope)
    with _LOCK:
        hud = _HUDS.get(key)
    if hud is None:
        return {"applied": False, "ignored": "not_running", "revision": 0, "marks": 0, "notes": 0}
    try:
        outcome = hud.applyState(overlayState)
    except Exception as exc:  # noqa: BLE001 - 单次更新失败不影响事件转发
        logger.debug("原生 HUD 应用覆盖层状态失败: %s", type(exc).__name__)
        return {"applied": False, "ignored": "apply_error", "error": type(exc).__name__}
    return dict(outcome or {})


def stopNativeHud(scope: Any, *, reason: str = "stopped") -> Dict[str, Any]:
    """停止并回收该会话的原生 HUD（幂等；未运行时如实 stopped=False）。"""
    key = _scopeKey(scope)
    with _LOCK:
        hud = _HUDS.pop(key, None)
    if hud is None:
        return {"stopped": False, "reason": "not_running", "status": nativeHudStatus(scope)}
    try:
        final = dict(hud.stop(timeout=3.0, reason=reason) or {})
    except Exception as exc:  # noqa: BLE001 - 停止失败如实进状态
        final = {
            "available": _platformSupported(),
            "platform": sys.platform,
            "running": False,
            "hwnd": 0,
            "reason": str(reason or "stopped"),
            "error": f"hud_stop_failed: {type(exc).__name__}: {exc}",
            "errors": [f"hud_stop_failed: {type(exc).__name__}: {exc}"],
        }
    final["reason"] = str(reason or "stopped")
    merged = {**_baseStatus(key[1]), **final, "session_key": key[1]}
    with _LOCK:
        _LAST_STATUS[key] = dict(merged)
    return {"stopped": True, "reason": str(reason or "stopped"), "status": merged}


def nativeHudSummary() -> Dict[str, Any]:
    """全局只读摘要（配置 + 活跃 HUD 数 + 最近错误；无 note 原文）。"""
    with _LOCK:
        active = len(_HUDS)
        errors = [
            str((status or {}).get("error") or "")
            for status in _LAST_STATUS.values()
            if (status or {}).get("error")
        ]
    return {
        **_configFields(),
        "available": _platformSupported(),
        "platform": sys.platform,
        "active_sessions": active,
        "running": active > 0,
        "last_error": errors[-1] if errors else "",
    }


def nativeHudStatus(scope: Any = None) -> Dict[str, Any]:
    """会话级原生 HUD 状态读面（配置 + 窗口样式/affinity/渲染状态）。"""
    if scope is None:
        return nativeHudSummary()
    key = _scopeKey(scope)
    with _LOCK:
        hud = _HUDS.get(key)
        last = dict(_LAST_STATUS.get(key) or {})
    if hud is not None:
        try:
            status = dict(hud.status() or {})
        except Exception as exc:  # noqa: BLE001 - 状态读回失败如实进状态
            status = {
                "available": _platformSupported(),
                "platform": sys.platform,
                "running": False,
                "reason": "status_error",
                "error": f"hud_status_failed: {type(exc).__name__}: {exc}",
                "errors": [f"hud_status_failed: {type(exc).__name__}: {exc}"],
            }
        return {**_baseStatus(key[1]), **status, "session_key": key[1]}
    if last:
        return {**_baseStatus(key[1]), **last, "session_key": key[1]}
    if not _platformSupported():
        return {
            **_baseStatus(key[1]),
            "available": False,
            "running": False,
            "reason": "platform_unsupported",
            "error": "",
            "errors": [],
        }
    return {
        **_baseStatus(key[1]),
        "running": False,
        "reason": "disabled" if not nativeHudConfig()["enabled"] else "not_started",
        "error": "",
        "errors": [],
    }


def resetNativeHudForTest() -> None:
    with _LOCK:
        huds = list(_HUDS.values())
        _HUDS.clear()
        _LAST_STATUS.clear()
    for hud in huds:
        try:
            hud.stop(timeout=2.0, reason="reset_for_test")
        except Exception as exc:  # noqa: BLE001 - 测试重置失败记日志
            logger.debug("测试重置停止 HUD 失败: %s", type(exc).__name__)
