# -*- coding: utf-8 -*-
"""三平台无障碍后端公共基类（macOS AX / Linux AT-SPI）。

平台差异收在 `client`（ax_native / atspi_native）；本类只做与 Windows
UiautomationBackend 同形的 manager 契约：get_window/walk/list_windows/
list_surfaces/动作链/效果见证。client 通过构造注入，Windows CI 用假 client 测。

client 协议（鸭子类型，缺任一方法即不可用）：
    available() -> bool
    frontmostWindow() -> handle|None
    findWindow(title: str) -> handle|None
    listWindows(limit: int) -> list[dict]      # 每行含 _handle；public 字段见下
    windowInfo(handle) -> dict                 # title/rect/pid/hwnd/kind/focused
    children(handle) -> list[handle]
    elementInfo(handle) -> dict|None           # role/name/rect/enabled/focused/value/
                                               # settable/invokable/togglable/expandable/
                                               # primary_action/toggle_action/expand_action/
                                               # toggle_state/pid/runtime_id
    performAction(handle, action: str) -> bool
    setValue(handle, value: str) -> str|None   # 返回读回值
    focus(handle) -> bool
    focusedElement() -> handle|None
    windowKeysForPid(pid: int) -> tuple|None   # 同进程顶层窗口的可比较标识

不谎称支持：client 缺失/不可用时动作抛 RuntimeError，由 manager 在
_create_real_backend 阶段就挡掉（平台不可用 ⇒ backend=None ⇒ 精确拒绝）。
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.computer_use.input_pacing import loadPyAutoGUI

logger = get_logger(__name__)

#: 口令控件值统一打码标记（RA-7；三平台后端唯一事实源）
PASSWORD_REDACTED = "[REDACTED]"

_PASSWORD_ROLE_MARKERS = frozenset(
    {"password", "password text", "passwordtext", "securetextfield", "axsecuretextfield"}
)


def elementIsPassword(info: Any) -> bool:
    """节点是否口令控件：显式 is_password 标记优先，其次角色名兜底。"""
    if not isinstance(info, dict):
        return False
    if info.get("is_password") is True:
        return True
    rawRole = str(info.get("role") or "").strip().lower()
    return rawRole in _PASSWORD_ROLE_MARKERS or rawRole.startswith("axsecure")


def maskPasswordElement(element: Dict[str, Any]) -> Dict[str, Any]:
    """对口令控件打码：公开 value 固定 [REDACTED]，原值仅留内部 _raw_value。

    内部 _raw_value 供语义追加写入（type_text_semantic）使用；公开投影与
    快照导出会剥掉下划线前缀键，不会泄漏到模型/审计面。
    """
    if not isinstance(element, dict):
        return element
    if not elementIsPassword(element):
        return element
    rawValue = element.get("value")
    if rawValue is not None and "_raw_value" not in element:
        element["_raw_value"] = rawValue
    element["value"] = PASSWORD_REDACTED
    element["is_password"] = True
    return element


def _rectTuple(rect: Any) -> Optional[Tuple[int, int, int, int]]:
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None
    try:
        values = tuple(int(v) for v in rect)
    except (TypeError, ValueError):
        return None
    if values[2] <= 0 or values[3] <= 0:
        return None
    return values  # type: ignore[return-value]


class AccessibilityBackendBase:
    """与 DesktopUIAManager 同面的跨平台语义后端基类。"""

    def __init__(self, client: Any = None):
        self._client = client
        self._lock = threading.RLock()
        self._surfaceHandles: Dict[int, Any] = {}
        self._nextSurfaceId = 1

    # ── 可用性 ──

    def is_available(self) -> bool:
        if self._client is None:
            return False
        try:
            return bool(self._client.available())
        except Exception:  # noqa: BLE001
            return False

    def _requireClient(self) -> Any:
        if not self.is_available():
            raise RuntimeError(
                f"{type(self).__name__} 不可用：平台依赖/权限未就绪（见 platform.desktopBackendAvailability）"
            )
        return self._client

    # ── 观察 ──

    def get_window(
        self,
        window_title: Optional[str] = None,
        surface_hwnd: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        client = self._requireClient()
        if surface_hwnd is not None:
            handle = self._handleForSurfaceId(int(surface_hwnd), client)
            if handle is None:
                return None
            info = client.windowInfo(handle)
            return self._windowFromInfo(info, handle) if info else None
        try:
            handle = client.findWindow(window_title) if window_title else client.frontmostWindow()
        except Exception as e:  # noqa: BLE001
            logger.debug("窗口解析失败: %s", e)
            return None
        if handle is None:
            return None
        info = client.windowInfo(handle)
        return self._windowFromInfo(info, handle) if info else None

    def walk(self, window: Dict[str, Any], max_nodes: int, max_depth: int) -> tuple:
        client = self._requireClient()
        root = window.get("_control")
        if root is None:
            raise RuntimeError("window info 缺少 _control")
        elements: List[Dict[str, Any]] = []
        stats = {"depth_truncated": False, "observed_max_depth": 0}

        def visit(handle: Any, depth: int) -> None:
            if len(elements) >= max_nodes:
                return
            if depth > max_depth:
                stats["depth_truncated"] = True
                return
            try:
                info = client.elementInfo(handle)
                children = client.children(handle)
            except Exception as e:  # noqa: BLE001 - 单个节点读失败不毁整棵树
                logger.debug("无障碍节点读取失败（跳过）: %s", e)
                return
            element = None
            if info is not None:
                element = self._elementFromInfo(info, handle, depth)
                elements.append(element)
                stats["observed_max_depth"] = max(stats["observed_max_depth"], depth)
            if children and element is not None and depth == max_depth:
                element["subtree_truncated"] = True
            for child in children or []:
                visit(child, depth + 1)

        visit(root, 0)
        return elements, stats

    def list_windows(self, limit: int = 50) -> list:
        client = self._requireClient()
        rows = client.listWindows(max(1, int(limit or 50))) or []
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            out.append(self._publicWindowRow(row))
        return out

    def list_surfaces(self, pid: Optional[int] = None, kind: Optional[str] = None) -> list:
        client = self._requireClient()
        try:
            # 原生 client 支持按 pid 收窄；旧式 fake 不接受该 kwarg 时退回全量再筛
            rows = (
                client.listWindows(500, pid=int(pid)) if pid is not None
                else client.listWindows(500)
            )
        except TypeError:
            rows = client.listWindows(500)
        rows = rows or []
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            rowPid = int(row.get("pid") or 0)
            if pid is not None and rowPid != int(pid):
                continue
            rowKind = str(row.get("kind") or "window")
            if kind and kind != "any" and rowKind != kind:
                continue
            if kind == "any" and rowKind == "window":
                continue
            public = self._publicWindowRow(row)
            public["hwnd"] = self._surfaceIdFor(row.get("_handle"), public.get("hwnd"))
            out.append(public)
        return out

    def getFocusedEntry(self) -> Optional[Dict[str, Any]]:
        """当前焦点控件原生口令证据（受保护输入门 AS-2 跨平台口）。"""
        try:
            client = self._requireClient()
            handle = client.focusedElement()
            if handle is None:
                return None
            info = client.elementInfo(handle)
            if not isinstance(info, dict):
                return None
            return {
                "protected": bool(elementIsPassword(info)),
                "role": str(info.get("role") or ""),
                "name": str(info.get("name") or ""),
            }
        except Exception:  # noqa: BLE001 - 原生读取失败按未知证据
            return None

    def get_focused_editable(self) -> Optional[Dict[str, Any]]:
        client = self._requireClient()
        try:
            handle = client.focusedElement()
        except Exception:  # noqa: BLE001
            return None
        if handle is None:
            return None
        info = client.elementInfo(handle)
        if not info:
            return None
        if not info.get("settable") and info.get("value") is None:
            return None
        return self._elementFromInfo(info, handle)

    # ── 语义动作（五级递降链的跨平台对应位）──

    def invoke(self, element: Dict[str, Any]) -> bool:
        client = self._requireClient()
        handle = element.get("_control")
        action = element.get("_primary_action")
        if handle is None or not action:
            return False
        try:
            return bool(client.performAction(handle, action))
        except Exception:  # noqa: BLE001
            return False

    def toggle(self, element: Dict[str, Any]) -> bool:
        client = self._requireClient()
        handle = element.get("_control")
        if handle is None:
            return False
        action = element.get("_toggle_action")
        try:
            if action and client.performAction(handle, action):
                return True
            state = element.get("_toggle_state")
            if element.get("settable") and state is not None:
                return client.setValue(handle, "0" if int(state) else "1") is not None
        except Exception:  # noqa: BLE001
            return False
        return False

    def expand(self, element: Dict[str, Any]) -> bool:
        client = self._requireClient()
        handle = element.get("_control")
        action = element.get("_expand_action") or "expand"
        if handle is None:
            return False
        try:
            return bool(client.performAction(handle, action))
        except Exception:  # noqa: BLE001
            return False

    def legacy_default(self, element: Dict[str, Any]) -> bool:
        """非 Windows 平台没有 LegacyIAccessible 对应位。"""
        return False

    def post_click(self, element: Dict[str, Any], button: str) -> bool:
        """非 Windows 平台没有 PostMessage 直投等价物。"""
        return False

    def global_click(self, element: Dict[str, Any], button: str) -> bool:
        rect = _rectTuple(element.get("rect"))
        if rect is None:
            return False
        try:
            pyautogui = loadPyAutoGUI()

            x = rect[0] + rect[2] // 2
            y = rect[1] + rect[3] // 2
            pyautogui.click(x=x, y=y, button=button or "left")
            return True
        except Exception as e:  # noqa: BLE001 - 全局兜底失败诚实返回 False
            logger.debug("全局点击失败: %s", e)
            return False

    def set_value(self, element: Dict[str, Any], value: str) -> Optional[str]:
        client = self._requireClient()
        handle = element.get("_control")
        if handle is None:
            return None
        try:
            return client.setValue(handle, value)
        except Exception:  # noqa: BLE001
            return None

    def focus(self, element: Dict[str, Any]) -> bool:
        client = self._requireClient()
        handle = element.get("_control")
        if handle is None:
            return False
        try:
            return bool(client.focus(handle))
        except Exception:  # noqa: BLE001
            return False

    def global_type(self, value: str) -> bool:
        try:
            pyautogui = loadPyAutoGUI()
            from neurova.computer_use.input_defaults import resolveInputPacing

            pyautogui.write(str(value), interval=resolveInputPacing().type_interval_seconds)
            return True
        except Exception as e:  # noqa: BLE001
            logger.debug("全局键入失败: %s", e)
            return False

    # ── 效果见证（卡 A 的跨平台对应）──

    def read_effect_state(self, element: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        client = self._requireClient()
        handle = element.get("_control")
        if handle is None:
            return None
        try:
            info = client.elementInfo(handle)
        except Exception:  # noqa: BLE001 - 读失败按元素已消失（alive=False）会误报，故作 None
            return None
        if info is None:
            return {
                "alive": False,
                "value": None,
                "toggled": None,
                "focused": False,
                "pid": 0,
                "windows": None,
            }
        pid = int(info.get("pid") or element.get("pid") or 0)
        windows = None
        if pid:
            try:
                windows = client.windowKeysForPid(pid)
            except Exception:  # noqa: BLE001
                windows = None
        return {
            "alive": True,
            "value": None if element.get("is_password") else info.get("value"),
            "toggled": info.get("toggle_state"),
            "focused": bool(info.get("focused")),
            "pid": pid,
            "windows": windows,
        }

    # ── 内部转换 ──

    def _elementFromInfo(
        self, info: Dict[str, Any], handle: Any, depth: Optional[int] = None
    ) -> Dict[str, Any]:
        element = {
            "role": str(info.get("role") or "custom"),
            "name": str(info.get("name") or ""),
            "rect": _rectTuple(info.get("rect")),
            "enabled": bool(info.get("enabled", True)),
            "value": info.get("value"),
            "focused": bool(info.get("focused", False)),
            "settable": bool(info.get("settable", False)),
            "invokable": bool(info.get("invokable", False)),
            "togglable": bool(info.get("togglable", False)),
            "expandable": bool(info.get("expandable", False)),
            "legacy_default": False,
            "runtime_id": info.get("runtime_id"),
            "hwnd": int(info.get("hwnd") or 0),
            "pid": int(info.get("pid") or 0),
            "_control": handle,
            "_primary_action": info.get("primary_action"),
            "_toggle_action": info.get("toggle_action"),
            "_expand_action": info.get("expand_action"),
            "_toggle_state": info.get("toggle_state"),
        }
        if depth is not None:
            element["depth"] = depth
        if elementIsPassword(info):
            element["is_password"] = True
        return maskPasswordElement(element)

    def _windowFromInfo(self, info: Dict[str, Any], handle: Any) -> Dict[str, Any]:
        window = {
            "title": str(info.get("title") or ""),
            "rect": _rectTuple(info.get("rect")),
            "pid": int(info.get("pid") or 0),
            "hwnd": int(info.get("hwnd") or 0),
            "kind": str(info.get("kind") or "window"),
            "owned_by": int(info.get("owned_by") or 0),
            "_control": handle,
        }
        return window

    def _publicWindowRow(self, row: Dict[str, Any]) -> Dict[str, Any]:
        public = {k: v for k, v in row.items() if not str(k).startswith("_")}
        public.setdefault("kind", "window")
        public["rect"] = _rectTuple(public.get("rect"))
        public["pid"] = int(public.get("pid") or 0)
        public["hwnd"] = int(public.get("hwnd") or 0)
        public["owned_by"] = int(public.get("owned_by") or 0)
        public["focused"] = bool(public.get("focused", False))
        return public

    def _surfaceIdFor(self, handle: Any, hwnd: Any) -> int:
        """surface 的稳定 id：client 给真 id 就用；否则进程内合成（跨进程复位）。"""
        try:
            value = int(hwnd or 0)
        except (TypeError, ValueError):
            value = 0
        if value:
            if handle is not None:
                self._surfaceHandles[value] = handle
            return value
        if handle is None:
            return 0
        for sid, existing in self._surfaceHandles.items():
            if existing is handle:
                return sid
        with self._lock:
            sid = self._nextSurfaceId
            self._nextSurfaceId += 1
            self._surfaceHandles[sid] = handle
            return sid

    def _handleForSurfaceId(self, surfaceId: int, client: Any) -> Any:
        handle = self._surfaceHandles.get(int(surfaceId))
        if handle is not None:
            return handle
        # 冷启动进程：扫描一次窗口并补映射（surface 合成 id 跨进程不稳定，
        # 找不到就诚实返回 None → manager 报 stale_generation）。
        try:
            for row in client.listWindows(500) or []:
                if not isinstance(row, dict):
                    continue
                sid = self._surfaceIdFor(row.get("_handle"), row.get("hwnd"))
                if sid == int(surfaceId):
                    return row.get("_handle")
        except Exception:  # noqa: BLE001
            return None
        return None
