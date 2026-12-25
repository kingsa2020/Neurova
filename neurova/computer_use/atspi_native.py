# -*- coding: utf-8 -*-
"""Linux AT-SPI2 原生客户端（pyatspi）。

只在 Linux + AT-SPI 总线可用时工作；其它平台 `available()` 恒 False。
AT-SPI 的应用对象没有可靠的跨进程 pid（取决于 at-spi 版本），故用
`app.name` 的 crc32 作为稳定的应用口径（同进程/跨进程一致），窗口行 pid
即这个合成值；真实进程号若 `get_process_id()` 可用则优先。
"""

from __future__ import annotations

import zlib
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

_ROLE_MAP = {
    "push button": "button",
    "button": "button",
    "toggle button": "button",
    "check box": "checkbox",
    "radio button": "radiobutton",
    "entry": "edit",
    "password text": "edit",
    "text": "text",
    "frame": "window",
    "window": "window",
    "dialog": "dialog",
    "alert": "dialog",
    "file chooser": "dialog",
    "menu": "menu",
    "menu bar": "menubar",
    "popup menu": "menu",
    "menu item": "menuitem",
    "check menu item": "menuitem",
    "radio menu item": "menuitem",
    "page tab": "tab",
    "page tab list": "tablist",
    "table": "table",
    "tree table": "table",
    "table cell": "dataitem",
    "table row": "dataitem",
    "list": "list",
    "list item": "listitem",
    "panel": "pane",
    "filler": "pane",
    "scroll pane": "pane",
    "label": "text",
    "tool tip": "tooltip",
    "status bar": "statusbar",
    "combo box": "combobox",
}


def _normRole(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    return _ROLE_MAP.get(text, text.replace(" ", "_") or "custom")


class AtspiNativeClient:
    """对 pyatspi 的最小封装（后端只依赖这个鸭子类型）。"""

    def __init__(self):
        self._pyatspi: Any = None
        self._desktop: Any = None
        self._loadError = ""

    def _load(self) -> None:
        if self._pyatspi is not None:
            return
        try:
            import pyatspi  # type: ignore
        except Exception as e:  # noqa: BLE001 - 非 Linux / 缺 pyatspi
            self._loadError = f"缺 pyatspi（apt install python3-pyatspi）: {e}"
            raise RuntimeError(self._loadError) from e
        try:
            desktop = pyatspi.Registry.getDesktop(0)
        except Exception as e:  # noqa: BLE001 - 总线未起
            self._loadError = f"AT-SPI 总线不可达（DBus/AT_SPI_BUS_ADDRESS）: {e}"
            raise RuntimeError(self._loadError) from e
        self._pyatspi, self._desktop = pyatspi, desktop

    def available(self) -> bool:
        try:
            self._load()
            return True
        except Exception:
            return False

    # ── 基础读取 ──

    def _children(self, obj: Any) -> List[Any]:
        try:
            return [obj.getChildAt(i) for i in range(int(obj.childCount))]
        except Exception:  # noqa: BLE001
            return []

    def _rawRole(self, obj: Any) -> str:
        try:
            return str(self._pyatspi.roleToString(obj.role))
        except Exception:  # noqa: BLE001
            try:
                return str(getattr(obj, "role", ""))
            except Exception:  # noqa: BLE001
                return ""

    def _role(self, obj: Any) -> str:
        return _normRole(self._rawRole(obj))

    def _isPassword(self, obj: Any) -> bool:
        if self._rawRole(obj).strip().lower() == "password text":
            return True
        return self._state(obj, "STATE_PROTECTED")

    def _name(self, obj: Any) -> str:
        try:
            return str(obj.name or "")
        except Exception:  # noqa: BLE001
            return ""

    def _rect(self, obj: Any) -> Optional[tuple]:
        try:
            extents = obj.getExtents(self._pyatspi.DESKTOP_COORDS)
            if not extents or len(extents) != 4:
                return None
            x, y, width, height = (int(v) for v in extents)
            if width <= 0 or height <= 0:
                return None
            return (x, y, width, height)
        except Exception:  # noqa: BLE001
            return None

    def _state(self, obj: Any, name: str) -> bool:
        try:
            return bool(obj.getState().contains(getattr(self._pyatspi, name)))
        except Exception:  # noqa: BLE001
            return False

    def _appFor(self, obj: Any) -> Any:
        try:
            return obj.getApplication()
        except Exception:  # noqa: BLE001
            return None

    def _appId(self, app: Any) -> int:
        if app is None:
            return 0
        try:
            pid = int(app.get_process_id())
            if pid:
                return pid
        except Exception:  # noqa: BLE001 - 旧版 pyatspi 无此方法
            pass
        try:
            name = str(app.name or "")
        except Exception:  # noqa: BLE001
            name = ""
        return int(zlib.crc32(name.encode("utf-8")) & 0x7FFFFFFF)

    def _actions(self, obj: Any) -> List[str]:
        try:
            action = obj.queryAction()
            if action is None:
                return []
            return [str(action.getName(i)) for i in range(int(action.nActions))]
        except Exception:  # noqa: BLE001
            return []

    def _value(self, obj: Any) -> Optional[str]:
        try:
            editable = obj.queryEditableText()
            if editable is not None:
                return str(editable.getText(0, -1))
        except Exception:  # noqa: BLE001
            pass
        try:
            text = obj.queryText()
            if text is not None:
                return str(text.getText(0, -1))
        except Exception:  # noqa: BLE001
            pass
        try:
            value = obj.queryValue()
            if value is not None:
                return str(value.currentValue)
        except Exception:  # noqa: BLE001
            pass
        return None

    def _settable(self, obj: Any) -> bool:
        try:
            return obj.queryEditableText() is not None
        except Exception:  # noqa: BLE001
            return False

    # ── 窗口 ──

    def _appWindows(self, app: Any) -> List[Any]:
        out = []
        for child in self._children(app):
            if self._role(child) in ("window", "dialog", "menu", "menubar", "tooltip"):
                out.append(child)
        return out

    def _rowFor(self, handle: Any) -> Optional[Dict[str, Any]]:
        try:
            role = self._role(handle)
            if role == "window":
                kind = "window"
            elif role == "dialog":
                kind = "dialog"
            elif role in ("menu", "menubar"):
                kind = "menu"
            elif role in ("tooltip", "popup"):
                kind = "popover"
            else:
                kind = "window"
            app = self._appFor(handle)
            return {
                "title": self._name(handle),
                "rect": self._rect(handle),
                "pid": self._appId(app),
                "hwnd": 0,
                "kind": kind,
                "owned_by": 0,
                "focused": self._state(handle, "STATE_FOCUSED"),
                "class_name": str(getattr(app, "name", "") or "") if app is not None else "",
                "_handle": handle,
            }
        except Exception:  # noqa: BLE001
            return None

    def windowInfo(self, handle: Any) -> Optional[Dict[str, Any]]:
        return self._rowFor(handle)

    def listWindows(self, limit: int = 50, pid: Optional[int] = None) -> List[Dict[str, Any]]:
        try:
            self._load()
        except Exception:
            return []
        rows: List[Dict[str, Any]] = []
        try:
            for app in self._children(self._desktop):
                if len(rows) >= limit:
                    break
                if pid is not None and self._appId(app) != int(pid):
                    continue
                for handle in self._appWindows(app):
                    if len(rows) >= limit:
                        break
                    row = self._rowFor(handle)
                    if row:
                        rows.append(row)
        except Exception as e:  # noqa: BLE001
            logger.debug("AT-SPI 窗口枚举失败: %s", e)
        return rows

    def findWindow(self, title: str) -> Any:
        needle = str(title or "").strip().lower()
        if not needle:
            return None
        for row in self.listWindows(200):
            if needle in str(row.get("title") or "").lower():
                return row.get("_handle")
        return None

    def _topLevelFor(self, obj: Any) -> Any:
        current = obj
        last = None
        for _ in range(32):
            try:
                role = self._role(current)
                if role in ("window", "dialog"):
                    last = current
                parent = current.parent
            except Exception:  # noqa: BLE001
                break
            if parent is None or self._role(parent) in ("application", "desktop"):
                break
            current = parent
        return last

    def frontmostWindow(self) -> Any:
        try:
            self._load()
            focused = self._pyatspi.Registry.getFocus()
            if focused is not None:
                top = self._topLevelFor(focused)
                if top is not None:
                    return top
        except Exception:  # noqa: BLE001
            pass
        rows = self.listWindows(1)
        return rows[0].get("_handle") if rows else None

    # ── 元素 ──

    def children(self, handle: Any) -> List[Any]:
        return self._children(handle)

    def elementInfo(self, handle: Any) -> Optional[Dict[str, Any]]:
        try:
            if self._appFor(handle) is None:
                return None  # 已销毁/不可达的 AT-SPI 对象：alive=False
            role = self._role(handle)
            actions = self._actions(handle)
            lowerActions = [a.lower() for a in actions]
            primary = next(
                (a for a in actions if a.lower() in ("click", "activate", "press", "toggle")),
                actions[0] if actions else None,
            )
            toggleAction = next((a for a in actions if "toggle" in a.lower()), None)
            expandAction = next((a for a in actions if "expand" in a.lower()), None)
            checked = self._state(handle, "STATE_CHECKED")
            expandable = self._state(handle, "STATE_EXPANDABLE") or bool(expandAction)
            return {
                "role": role,
                "name": self._name(handle),
                "rect": self._rect(handle),
                "enabled": self._state(handle, "STATE_ENABLED"),
                "focused": self._state(handle, "STATE_FOCUSED"),
                "value": self._value(handle),
                "settable": self._settable(handle),
                "invokable": bool(primary),
                "togglable": role in ("checkbox", "radiobutton")
                or "toggle" in lowerActions,
                "expandable": bool(expandable),
                "primary_action": primary,
                "toggle_action": toggleAction or primary,
                "expand_action": expandAction,
                "toggle_state": (1 if checked else 0)
                if role in ("checkbox", "radiobutton") else None,
                "is_password": self._isPassword(handle),
                "pid": self._appId(self._appFor(handle)),
                "runtime_id": None,
                "hwnd": 0,
            }
        except Exception as e:  # noqa: BLE001
            logger.debug("AT-SPI 元素读取失败: %s", e)
            return None

    # ── 动作 ──

    def performAction(self, handle: Any, action: str) -> bool:
        try:
            self._load()
            query = handle.queryAction()
            if query is None:
                return False
            target = str(action or "").lower()
            for i in range(int(query.nActions)):
                if str(query.getName(i)).lower() == target:
                    return bool(query.doAction(i))
            return bool(query.doAction(0)) if int(query.nActions) > 0 else False
        except Exception:  # noqa: BLE001
            return False

    def setValue(self, handle: Any, value: str) -> Optional[str]:
        try:
            self._load()
            editable = handle.queryEditableText()
            if editable is None:
                return None
            editable.setTextContents(str(value))
            return str(editable.getText(0, -1))
        except Exception:  # noqa: BLE001
            return None

    def focus(self, handle: Any) -> bool:
        try:
            self._load()
            component = handle.queryComponent()
            if component is None:
                return False
            return bool(component.grabFocus())
        except Exception:  # noqa: BLE001
            return False

    def focusedElement(self) -> Any:
        try:
            self._load()
            return self._pyatspi.Registry.getFocus()
        except Exception:  # noqa: BLE001
            return None

    def windowKeysForPid(self, pid: int) -> Optional[tuple]:
        try:
            keys = []
            for row in self.listWindows(200):
                if int(row.get("pid") or 0) == int(pid):
                    keys.append((row.get("title"), row.get("rect")))
            return tuple(keys)
        except Exception:  # noqa: BLE001
            return None
