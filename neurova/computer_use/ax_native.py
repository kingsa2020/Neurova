# -*- coding: utf-8 -*-
"""macOS AX 原生客户端（pyobjc ApplicationServices/Quartz/AppKit）。

只在 macOS 可用；其它平台 `available()` 恒 False，不抛 import 错误。
属性名一律用 AX 字符串常量（"AXTitle" 等）而不是 pyobjc 常量名，减少
不同 pyobjc 版本导出差异；所有 AX 调用按 (err, value) 解包并 fail-soft。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

# AX 角色 → 本仓 role 词（与 Windows backend 的 ControlTypeName 归一化同形）
_ROLE_MAP = {
    "AXButton": "button",
    "AXCheckBox": "checkbox",
    "AXRadioButton": "radiobutton",
    "AXTextField": "edit",
    "AXTextArea": "edit",
    "AXComboBox": "combobox",
    "AXPopUpButton": "combobox",
    "AXMenuItem": "menuitem",
    "AXMenuBarItem": "menuitem",
    "AXMenu": "menu",
    "AXMenuBar": "menubar",
    "AXWindow": "window",
    "AXSheet": "dialog",
    "AXTable": "table",
    "AXOutline": "tree",
    "AXRow": "dataitem",
    "AXCell": "dataitem",
    "AXList": "list",
    "AXScrollArea": "pane",
    "AXGroup": "pane",
    "AXStaticText": "text",
    "AXImage": "image",
    "AXSecureTextField": "edit",
}


def _normRole(raw: Any) -> str:
    text = str(raw or "")
    if text in _ROLE_MAP:
        return _ROLE_MAP[text]
    if text.startswith("AX"):
        text = text[2:]
    return text.lower() or "custom"


class AxNativeClient:
    """对 AX C API 的最小封装（后端只依赖这个鸭子类型）。"""

    def __init__(self):
        self._as: Any = None
        self._quartz: Any = None
        self._appkit: Any = None
        self._loadError = ""

    def _load(self) -> None:
        if self._as is not None:
            return
        try:
            import AppKit  # type: ignore
            import ApplicationServices  # type: ignore
            import Quartz  # type: ignore
        except Exception as e:  # noqa: BLE001 - 非 macOS / 缺 pyobjc
            self._loadError = f"缺 pyobjc ApplicationServices/Cocoa/Quartz: {e}"
            raise RuntimeError(self._loadError) from e
        self._as, self._quartz, self._appkit = ApplicationServices, Quartz, AppKit

    def available(self) -> bool:
        try:
            self._load()
            return True
        except Exception:
            return False

    # ── AX 基础调用 ──

    def _copy(self, element: Any, attr: str) -> Any:
        try:
            err, value = self._as.AXUIElementCopyAttributeValue(element, attr, None)
            return value if err == 0 else None
        except Exception:  # noqa: BLE001
            return None

    def _pid(self, element: Any) -> int:
        try:
            err, pid = self._as.AXUIElementGetPid(element, None)
            return int(pid) if err == 0 else 0
        except Exception:  # noqa: BLE001
            return 0

    def _rect(self, element: Any) -> Optional[tuple]:
        position = self._copy(element, "AXPosition")
        size = self._copy(element, "AXSize")
        if position is None or size is None:
            return None
        try:
            okp, point = self._quartz.AXValueGetValue(
                position, self._quartz.kAXValueCGPointType, None
            )
            oks, extent = self._quartz.AXValueGetValue(
                size, self._quartz.kAXValueCGSizeType, None
            )
            if not okp or not oks:
                return None
            return (int(point.x), int(point.y), int(extent.width), int(extent.height))
        except Exception:  # noqa: BLE001
            return None

    def _actions(self, element: Any) -> List[str]:
        try:
            err, names = self._as.AXUIElementCopyActionNames(element, None)
            if err != 0 or not names:
                return []
            return [str(name) for name in names]
        except Exception:  # noqa: BLE001
            return []

    def _settable(self, element: Any) -> bool:
        try:
            err, settable = self._as.AXUIElementIsAttributeSettable(
                element, "AXValue", None
            )
            return bool(err == 0 and settable)
        except Exception:  # noqa: BLE001
            return False

    def _title(self, element: Any) -> str:
        for attr in ("AXTitle", "AXDescription"):
            value = self._copy(element, attr)
            if isinstance(value, str) and value:
                return value
        value = self._copy(element, "AXValue")
        return str(value) if isinstance(value, str) else ""

    def _subrole(self, element: Any) -> str:
        return str(self._copy(element, "AXSubrole") or "")

    def _kind(self, element: Any) -> str:
        role = str(self._copy(element, "AXRole") or "")
        subrole = self._subrole(element)
        if role in ("AXMenu", "AXMenuBar") or "Menu" in subrole:
            return "menu"
        if role == "AXWindow":
            if subrole in ("AXDialog", "AXSheet", "AXSystemDialog"):
                return "dialog"
            if subrole == "AXFloatingWindow":
                return "popover"
            return "window"
        if role in ("AXSheet",):
            return "dialog"
        return "window"

    # ── 窗口 ──

    def _runningApps(self) -> List[Any]:
        workspace = self._appkit.NSWorkspace.sharedWorkspace()
        apps = workspace.runningApplications() or []
        out = []
        for app in apps:
            try:
                policy = int(app.activationPolicy())
            except Exception:  # noqa: BLE001
                policy = 0
            if policy in (0, 1):  # Regular / Accessory（菜单栏 app 也算）
                out.append(app)
        return out

    def _appWindowHandles(self, pid: int) -> List[Any]:
        app = self._as.AXUIElementCreateApplication(int(pid))
        windows = self._copy(app, "AXWindows")
        return list(windows or [])

    def windowInfo(self, handle: Any) -> Optional[Dict[str, Any]]:
        try:
            return {
                "title": self._title(handle),
                "rect": self._rect(handle),
                "pid": self._pid(handle),
                "hwnd": 0,
                "kind": self._kind(handle),
                "owned_by": 0,
                "focused": bool(self._copy(handle, "AXFocused") or False),
                "class_name": "",
            }
        except Exception:  # noqa: BLE001
            return None

    def listWindows(self, limit: int = 50, pid: Optional[int] = None) -> List[Dict[str, Any]]:
        try:
            self._load()
            frontPid = int(
                self._appkit.NSWorkspace.sharedWorkspace()
                .frontmostApplication()
                .processIdentifier()
            )
        except Exception:  # noqa: BLE001
            frontPid = 0
        rows: List[Dict[str, Any]] = []
        try:
            self._load()
            apps = self._runningApps()
            if pid is not None:
                apps = [
                    app for app in apps
                    if int(app.processIdentifier()) == int(pid)
                ]
            for app in apps:
                if len(rows) >= limit:
                    break
                try:
                    appPid = int(app.processIdentifier())
                except Exception:  # noqa: BLE001
                    continue
                for handle in self._appWindowHandles(appPid):
                    if len(rows) >= limit:
                        break
                    info = self.windowInfo(handle)
                    if not info:
                        continue
                    info["focused"] = bool(appPid == frontPid and info.get("focused"))
                    info["_handle"] = handle
                    rows.append(info)
                if len(rows) < limit:
                    # 菜单栏是 app 级 surface（无窗口）；列出来供 wait_surface/list_surfaces
                    appElement = self._as.AXUIElementCreateApplication(appPid)
                    menuBar = self._copy(appElement, "AXMenuBar")
                    if menuBar is not None:
                        try:
                            appName = str(app.localizedName() or "")
                        except Exception:  # noqa: BLE001
                            appName = ""
                        rows.append({
                            "title": appName, "rect": None, "pid": appPid, "hwnd": 0,
                            "kind": "menu", "owned_by": 0, "focused": False,
                            "class_name": "", "_handle": menuBar,
                        })
        except Exception as e:  # noqa: BLE001
            logger.debug("AX 窗口枚举失败: %s", e)
        return rows

    def findWindow(self, title: str) -> Any:
        needle = str(title or "").strip().lower()
        if not needle:
            return None
        for row in self.listWindows(200):
            if str(row.get("kind") or "window") not in ("window", "dialog"):
                continue  # 菜单栏与副窗口不承接按标题找主窗口
            if needle in str(row.get("title") or "").lower():
                return row.get("_handle")
        return None

    def frontmostWindow(self) -> Any:
        try:
            self._load()
            workspace = self._appkit.NSWorkspace.sharedWorkspace()
            pid = int(workspace.frontmostApplication().processIdentifier())
            app = self._as.AXUIElementCreateApplication(pid)
            focused = self._copy(app, "AXFocusedWindow")
            if focused is not None:
                return focused
            windows = self._appWindowHandles(pid)
            return windows[0] if windows else None
        except Exception:  # noqa: BLE001
            return None

    # ── 元素 ──

    def children(self, handle: Any) -> List[Any]:
        try:
            return list(self._copy(handle, "AXChildren") or [])
        except Exception:  # noqa: BLE001
            return []

    def elementInfo(self, handle: Any) -> Optional[Dict[str, Any]]:
        try:
            roleRaw = self._copy(handle, "AXRole")
            if roleRaw is None and self._pid(handle) == 0:
                return None  # 无效/已销毁的 AXUIElement：alive=False 而非空元素
            role = _normRole(roleRaw)
            subrole = self._subrole(handle)
            isPassword = (
                str(roleRaw or "") == "AXSecureTextField"
                or subrole == "AXSecureTextField"
            )
            actions = self._actions(handle)
            lowerActions = {action.lower() for action in actions}
            value = self._copy(handle, "AXValue")
            if isinstance(value, (bool, int)):
                toggleState = int(value)
            else:
                toggleState = None
            settable = self._settable(handle)
            pressAction = next(
                (a for a in actions if a.lower().endswith("press")), None
            )
            expandAction = next(
                (a for a in actions if "expand" in a.lower()), None
            )
            toggleAction = next(
                (a for a in actions if a.lower().endswith(("press", "toggle"))), None
            )
            enabledRaw = self._copy(handle, "AXEnabled")
            return {
                "role": role,
                "name": self._title(handle),
                "rect": self._rect(handle),
                "enabled": True if enabledRaw is None else bool(enabledRaw),
                "focused": bool(self._copy(handle, "AXFocused") or False),
                "value": value if isinstance(value, str) else (
                    str(value) if value is not None and toggleState is None else None
                ),
                "settable": settable,
                "invokable": bool(pressAction),
                "togglable": role in ("checkbox", "radiobutton", "switch")
                or "toggle" in lowerActions,
                "expandable": bool(expandAction),
                "primary_action": pressAction,
                "toggle_action": toggleAction,
                "expand_action": expandAction,
                "toggle_state": toggleState,
                "is_password": isPassword,
                "pid": self._pid(handle),
                "runtime_id": None,
                "hwnd": 0,
            }
        except Exception as e:  # noqa: BLE001
            logger.debug("AX 元素读取失败: %s", e)
            return None

    # ── 动作 ──

    def performAction(self, handle: Any, action: str) -> bool:
        try:
            self._load()
            return int(self._as.AXUIElementPerformAction(handle, action)) == 0
        except Exception:  # noqa: BLE001
            return False

    def setValue(self, handle: Any, value: str) -> Optional[str]:
        try:
            self._load()
            err = self._as.AXUIElementSetAttributeValue(handle, "AXValue", str(value))
            if int(err) != 0:
                return None
            readback = self._copy(handle, "AXValue")
            return str(readback) if readback is not None else None
        except Exception:  # noqa: BLE001
            return None

    def focus(self, handle: Any) -> bool:
        try:
            self._load()
            err = self._as.AXUIElementSetAttributeValue(handle, "AXFocused", True)
            if int(err) == 0:
                return True
            return self.performAction(handle, "AXRaise")
        except Exception:  # noqa: BLE001
            return False

    def focusedElement(self) -> Any:
        try:
            self._load()
            system = self._as.AXUIElementCreateSystemWide()
            return self._copy(system, "AXFocusedUIElement")
        except Exception:  # noqa: BLE001
            return None

    def windowKeysForPid(self, pid: int) -> Optional[tuple]:
        try:
            keys = []
            for handle in self._appWindowHandles(int(pid)):
                info = self.windowInfo(handle)
                if info:
                    keys.append((info.get("title"), info.get("rect")))
            # 菜单栏子项计入见证：菜单打开/关闭常不改变 AXWindows
            appElement = self._as.AXUIElementCreateApplication(int(pid))
            menuBar = self._copy(appElement, "AXMenuBar")
            if menuBar is not None:
                children = self._copy(menuBar, "AXChildren") or []
                keys.append(("menubar", tuple(self._title(child) for child in children)))
            return tuple(keys)
        except Exception:  # noqa: BLE001
            return None
