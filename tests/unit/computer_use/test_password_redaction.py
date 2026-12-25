# -*- coding: utf-8 -*-
"""RA-7 语义树口令字段打码（远程操控治理批，独立小修）。

观察面（snapshot / 导出 / 焦点可编辑元素）对标记为口令的控件值统一输出
`[REDACTED]` 并标 `is_password: true`；原始值仅留内部 `_raw_value` 供语义追加
写入使用，不进公开序列化面；set_value/type_text_semantic 的 value_readback
对密码控件同样打码。普通文本控件不受影响，index/click_element 寻址不变。
"""
from __future__ import annotations

import json

import pytest

from neurova.computer_use.accessibility_base import (
    PASSWORD_REDACTED,
    AccessibilityBackendBase,
)
from neurova.computer_use.ax_native import AxNativeClient
from neurova.computer_use.atspi_native import AtspiNativeClient
from neurova.computer_use.desktop_uia import DesktopUIAManager, UiautomationBackend

SECRET = "s3cr3t-pass"


class FakeClient:
    """最小三平台 client 替身（窗口 + 口令 edit + 普通 edit + 按钮）。"""

    def __init__(self, password_role: str = "edit"):
        self.availableFlag = True
        self.window = {
            "title": "登录", "rect": (0, 0, 400, 300), "pid": 7,
            "hwnd": 0, "kind": "window", "focused": True, "_handle": "w1",
        }
        self.elements = {
            "w1": {"role": "window", "name": "登录", "rect": (0, 0, 400, 300),
                   "enabled": True, "focused": True, "value": None,
                   "settable": False, "invokable": False, "togglable": False,
                   "expandable": False, "pid": 7, "runtime_id": None},
            "pw": {"role": password_role, "name": "密码", "rect": (10, 10, 200, 30),
                   "enabled": True, "focused": False, "value": SECRET,
                   "is_password": True, "settable": True, "invokable": True,
                   "primary_action": "press", "togglable": False,
                   "expandable": False, "pid": 7, "runtime_id": "7.1"},
            "ed": {"role": "edit", "name": "用户名", "rect": (10, 50, 200, 30),
                   "enabled": True, "focused": False, "value": "alice",
                   "settable": True, "invokable": False, "togglable": False,
                   "expandable": False, "pid": 7, "runtime_id": "7.2"},
            "btn": {"role": "button", "name": "登录", "rect": (10, 90, 80, 30),
                    "enabled": True, "focused": False, "value": "",
                    "settable": False, "invokable": True, "togglable": False,
                    "expandable": False, "primary_action": "press", "pid": 7,
                    "runtime_id": "7.3"},
        }
        self.childrenMap = {"w1": ["pw", "ed", "btn"], "pw": [], "ed": [], "btn": []}
        self.actions = []
        self.setValues = []

    def available(self):
        return self.availableFlag

    def frontmostWindow(self):
        return "w1"

    def findWindow(self, title):
        return "w1" if title in "登录" else None

    def listWindows(self, limit=50, pid=None):
        return [dict(self.window)]

    def windowInfo(self, handle):
        return dict(self.window) if handle == "w1" else None

    def children(self, handle):
        return list(self.childrenMap.get(handle, []))

    def elementInfo(self, handle):
        info = self.elements.get(handle)
        return dict(info) if info is not None else None

    def performAction(self, handle, action):
        self.actions.append((handle, action))
        return True

    def setValue(self, handle, value):
        self.setValues.append((handle, value))
        if handle not in self.elements:
            return None
        self.elements[handle]["value"] = str(value)
        return str(value)

    def focus(self, handle):
        self.focused = handle
        return True

    def focusedElement(self):
        return "pw"

    def windowKeysForPid(self, pid):
        return ("w1",)


class TestBaseBackendRedaction:
    def test_snapshot_redacts_password_value(self):
        backend = AccessibilityBackendBase(FakeClient())
        mgr = DesktopUIAManager(backend=backend)
        snap = mgr.snapshot(window_title="登录")
        assert snap["success"] is True
        blob = json.dumps(snap, ensure_ascii=False, default=str)
        assert SECRET not in blob, "口令明文不得出现在快照序列化结果中"
        pw = next(el for el in snap["elements"] if el["name"] == "密码")
        assert pw["value"] == PASSWORD_REDACTED
        assert pw["is_password"] is True
        ed = next(el for el in snap["elements"] if el["name"] == "用户名")
        assert ed["value"] == "alice", "普通文本控件不受影响"
        assert not ed.get("is_password")

    def test_password_role_marker_without_flag(self):
        client = FakeClient(password_role="password")
        client.elements["pw"].pop("is_password")
        backend = AccessibilityBackendBase(client)
        win = backend.get_window("登录")
        elements, _stats = backend.walk(win, 50, 8)
        pw = next(el for el in elements if el["name"] == "密码")
        assert pw["value"] == PASSWORD_REDACTED
        assert pw["is_password"] is True

    def test_click_element_still_addresses_password_field(self):
        client = FakeClient()
        backend = AccessibilityBackendBase(client)
        mgr = DesktopUIAManager(backend=backend)
        snap = mgr.snapshot(window_title="登录")
        pwIndex = next(el["index"] for el in snap["elements"] if el["name"] == "密码")
        out = mgr.click_element(index=pwIndex, window_title="登录",
                                generation=snap["generation"])
        assert out["success"] is True

    def test_set_value_readback_redacted_for_password(self):
        backend = AccessibilityBackendBase(FakeClient())
        mgr = DesktopUIAManager(backend=backend)
        snap = mgr.snapshot(window_title="登录")
        pwIndex = next(el["index"] for el in snap["elements"] if el["name"] == "密码")
        out = mgr.set_value(value="newpass", index=pwIndex, window_title="登录",
                            generation=snap["generation"])
        assert out["success"] is True
        assert out["value_readback"] == PASSWORD_REDACTED
        assert "newpass" not in json.dumps(out, ensure_ascii=False)

    def test_type_text_semantic_appends_to_raw_value_but_masks_readback(self):
        client = FakeClient()
        backend = AccessibilityBackendBase(client)
        mgr = DesktopUIAManager(backend=backend)
        out = mgr.type_text_semantic("2")
        assert out is not None and out["success"] is True
        assert client.setValues == [("pw", SECRET + "2")], "内部追加须用原始值"
        assert out["value_readback"] == PASSWORD_REDACTED

    def test_export_session_has_no_secret(self):
        backend = AccessibilityBackendBase(FakeClient())
        mgr = DesktopUIAManager(backend=backend)
        mgr.snapshot(window_title="登录")
        exported = mgr.exportSession(window_title="登录")
        assert exported is not None
        assert SECRET not in json.dumps(exported, ensure_ascii=False, default=str)


class _ValuePatternLike:
    def __init__(self, value):
        self.Value = value


class _RectLike:
    left = 10
    top = 20
    right = 110
    bottom = 50


class _WinCtrl:
    def __init__(self, *, password: bool, value: str):
        self.ControlTypeName = "EditControl"
        self.Name = "密码" if password else "用户名"
        self.IsEnabled = True
        self.HasKeyboardFocus = False
        self.IsPassword = password
        self.BoundingRectangle = _RectLike()
        self.NativeWindowHandle = 0
        self._value = value

    def GetValuePattern(self):
        return _ValuePatternLike(self._value)

    def GetRuntimeId(self):
        return [1, 2]


class TestWindowsBackendRedaction:
    def test_password_control_value_redacted(self):
        info = UiautomationBackend()._element_info(_WinCtrl(password=True, value=SECRET))
        assert info["is_password"] is True
        assert info["value"] == PASSWORD_REDACTED
        public = {k: v for k, v in info.items() if not str(k).startswith("_")}
        assert SECRET not in str(public), "明文不得留在公开字段（只可留 _raw_value）"
        assert info.get("_raw_value") == SECRET

    def test_normal_control_value_unchanged(self):
        info = UiautomationBackend()._element_info(_WinCtrl(password=False, value="alice"))
        assert info["value"] == "alice"
        assert not info.get("is_password")

    def test_manager_snapshot_redacts_password_node(self):
        class Backend:
            def get_window(self, title=None):
                return {"title": "登录", "rect": (0, 0, 400, 300), "pid": 7,
                        "hwnd": 0, "kind": "window"}

            def walk(self, window, max_nodes, max_depth):
                el = UiautomationBackend()._element_info(_WinCtrl(password=True, value=SECRET))
                return [el], {"depth_truncated": False, "observed_max_depth": 0}

            def list_surfaces(self, pid=None, kind=None):
                return []

        mgr = DesktopUIAManager(backend=Backend())
        snap = mgr.snapshot(window_title="登录")
        assert snap["success"] is True
        blob = json.dumps(snap, ensure_ascii=False, default=str)
        assert SECRET not in blob
        assert snap["elements"][0]["value"] == PASSWORD_REDACTED


class _FakeAxClient(AxNativeClient):
    def _copy(self, element, attr):
        return element.get(attr)

    def _rect(self, element):
        return (0, 0, 100, 30)

    def _actions(self, element):
        return []

    def _settable(self, element):
        return True

    def _pid(self, element):
        return 9


class TestAxNativeRedaction:
    def test_secure_text_field_marked_and_masked(self):
        handle = {
            "AXRole": "AXTextField",
            "AXSubrole": "AXSecureTextField",
            "AXValue": SECRET,
            "AXTitle": "密码",
            "AXEnabled": True,
            "AXFocused": False,
        }
        client = _FakeAxClient()
        info = client.elementInfo(handle)
        assert info["is_password"] is True
        assert info["value"] == SECRET  # client 层留原值
        backend = AccessibilityBackendBase(client)
        el = backend._elementFromInfo(info, handle, 0)
        assert el["value"] == PASSWORD_REDACTED
        assert el["is_password"] is True
        assert el.get("_raw_value") == SECRET

    def test_secure_role_variant_marked(self):
        handle = {
            "AXRole": "AXSecureTextField",
            "AXValue": SECRET,
            "AXTitle": "密码",
            "AXEnabled": True,
            "AXFocused": False,
        }
        info = _FakeAxClient().elementInfo(handle)
        assert info["is_password"] is True

    def test_plain_text_field_unchanged(self):
        handle = {
            "AXRole": "AXTextField",
            "AXSubrole": "",
            "AXValue": "alice",
            "AXTitle": "用户名",
            "AXEnabled": True,
            "AXFocused": False,
        }
        info = _FakeAxClient().elementInfo(handle)
        assert not info.get("is_password")
        el = AccessibilityBackendBase(_FakeAxClient())._elementFromInfo(info, handle, 0)
        assert el["value"] == "alice"


class _FakeDesktopState:
    def contains(self, state):
        return False


class _FakeEditable:
    def __init__(self, text):
        self._text = text

    def getText(self, start, end):
        return self._text

    def setTextContents(self, value):
        self._text = value


class _FakeApp:
    def get_process_id(self):
        return 7


class _FakeAtspiObj:
    def __init__(self, role_raw="password text", value=SECRET):
        self.role = 42
        self.name = "密码"
        self._value = value
        self._app = _FakeApp()

    def getApplication(self):
        return self._app

    def queryAction(self):
        return None

    def getState(self):
        return _FakeDesktopState()

    def getExtents(self, coords):
        return (10, 20, 100, 30)

    def queryEditableText(self):
        return _FakeEditable(self._value)

    def queryText(self):
        return None


class _FakePyatspi:
    @staticmethod
    def roleToString(role):
        return "password text"


class TestAtspiNativeRedaction:
    def test_password_text_role_marked(self):
        client = AtspiNativeClient()
        client._pyatspi = _FakePyatspi()
        obj = _FakeAtspiObj()
        info = client.elementInfo(obj)
        assert info is not None
        assert info["role"] == "edit", "口令角色仍归 edit（寻址兼容）"
        assert info["is_password"] is True
        el = AccessibilityBackendBase(client)._elementFromInfo(info, obj, 0)
        assert el["value"] == PASSWORD_REDACTED
        assert el.get("_raw_value") == SECRET
        assert SECRET not in json.dumps(
            {k: v for k, v in el.items() if not str(k).startswith("_")},
            ensure_ascii=False,
        )

    def test_ordinary_role_not_marked(self):
        class PlainPyatspi:
            @staticmethod
            def roleToString(role):
                return "entry"

        client = AtspiNativeClient()
        client._pyatspi = PlainPyatspi()
        obj = _FakeAtspiObj()
        info = client.elementInfo(obj)
        assert info["role"] == "edit"
        assert not info.get("is_password")
