# -*- coding: utf-8 -*-
"""三平台无障碍后端公共基类（macOS AX / Linux AT-SPI 的共享逻辑）。

平台原生 client 无法在本机（Windows）实例化，故用假 client 验证：
- 观察面（get_window/walk/list_windows/list_surfaces/get_focused_editable）
- 动作链（invoke/toggle/expand/set_value/focus）与效果见证
- surface 合成 id 寻址、无 client 时诚实拒绝
"""

import pytest

from neurova.computer_use import desktop_uia
from neurova.computer_use.accessibility_base import AccessibilityBackendBase
from neurova.computer_use.backends_linux import AtspiBackend
from neurova.computer_use.backends_macos import MacAccessibilityBackend


class FakeAccessibilityClient:
    def __init__(self):
        self.availableFlag = True
        self.window = {
            "title": "记事本", "rect": (0, 0, 800, 600), "pid": 4242,
            "hwnd": 0, "kind": "window", "focused": True, "_handle": "w1",
        }
        self.surfaces = [
            {"title": "文件", "rect": (0, 0, 200, 300), "pid": 4242,
             "hwnd": 0, "kind": "menu", "owned_by": 0, "focused": False,
             "_handle": "m1"},
            {"title": "另存为", "rect": (0, 0, 400, 300), "pid": 4242,
             "hwnd": 0, "kind": "dialog", "owned_by": 0, "focused": False,
             "_handle": "d1"},
        ]
        self.elements = {
            "w1": {"role": "window", "name": "记事本", "rect": (0, 0, 800, 600),
                   "enabled": True, "focused": True, "value": None,
                   "settable": False, "invokable": False, "togglable": False,
                   "expandable": False, "pid": 4242, "runtime_id": None},
            "b1": {"role": "button", "name": "确定", "rect": (10, 20, 80, 30),
                   "enabled": True, "focused": False, "value": "",
                   "settable": False, "invokable": True, "togglable": False,
                   "expandable": False, "primary_action": "click",
                   "pid": 4242, "runtime_id": None},
            "e1": {"role": "edit", "name": "输入", "rect": (10, 60, 200, 30),
                   "enabled": True, "focused": False, "value": "",
                   "settable": True, "invokable": False, "togglable": False,
                   "expandable": False, "pid": 4242, "runtime_id": None},
            "m1": {"role": "menu", "name": "文件", "rect": (0, 0, 200, 300),
                   "enabled": True, "focused": False, "value": None,
                   "settable": False, "invokable": False, "togglable": False,
                   "expandable": False, "pid": 4242, "runtime_id": None},
            "d1": {"role": "dialog", "name": "另存为", "rect": (0, 0, 400, 300),
                   "enabled": True, "focused": False, "value": None,
                   "settable": False, "invokable": False, "togglable": False,
                   "expandable": False, "pid": 4242, "runtime_id": None},
        }
        self.childrenMap = {"w1": ["b1", "e1"], "b1": [], "e1": [], "m1": [], "d1": []}
        self.actions = []
        self.focused = "e1"

    def available(self):
        return self.availableFlag

    def frontmostWindow(self):
        return "w1"

    def findWindow(self, title):
        return "w1" if title.lower() in "记事本" else None

    def listWindows(self, limit=50):
        return [dict(self.window)] + [dict(row) for row in self.surfaces][: max(0, limit - 1)]

    def windowInfo(self, handle):
        if handle == "w1":
            return dict(self.window)
        for row in self.surfaces:
            if row["_handle"] == handle:
                return dict(row)
        return None

    def children(self, handle):
        return list(self.childrenMap.get(handle, []))

    def elementInfo(self, handle):
        info = self.elements.get(handle)
        return dict(info) if info is not None else None

    def performAction(self, handle, action):
        self.actions.append((handle, action))
        if handle == "b1":
            self.elements["b1"]["value"] = "changed"
        return True

    def setValue(self, handle, value):
        if handle not in self.elements:
            return None
        self.elements[handle]["value"] = str(value)
        return str(value)

    def focus(self, handle):
        self.focused = handle
        return True

    def focusedElement(self):
        return self.focused

    def windowKeysForPid(self, pid):
        return ("w1", "m1", "d1")


@pytest.fixture()
def backend():
    return AccessibilityBackendBase(FakeAccessibilityClient())


class TestObservation:
    def test_get_window_by_title_and_frontmost(self, backend):
        win = backend.get_window("记事本")
        assert win["title"] == "记事本" and win["pid"] == 4242
        win2 = backend.get_window()
        assert win2["_control"] == "w1"

    def test_walk_elements_and_depth(self, backend):
        win = backend.get_window("记事本")
        elements, stats = backend.walk(win, 100, 8)
        names = [el["name"] for el in elements]
        assert names[:3] == ["记事本", "确定", "输入"]
        assert elements[1]["invokable"] is True
        assert elements[0]["depth"] == 0 and elements[1]["depth"] == 1
        assert stats["depth_truncated"] is False

    def test_list_windows_and_surfaces(self, backend):
        rows = backend.list_windows()
        assert rows[0]["title"] == "记事本"
        assert all("_handle" not in row for row in rows)

        menus = backend.list_surfaces(pid=4242, kind="menu")
        assert len(menus) == 1 and menus[0]["kind"] == "menu"
        assert menus[0]["hwnd"] > 0

        anyRows = backend.list_surfaces(pid=4242, kind="any")
        assert {row["kind"] for row in anyRows} == {"menu", "dialog"}

    def test_surface_hwnd_addressing(self, backend):
        menus = backend.list_surfaces(pid=4242, kind="menu")
        hwnd = menus[0]["hwnd"]
        win = backend.get_window(None, surface_hwnd=hwnd)
        assert win is not None and win["kind"] == "menu"

    def test_focused_editable(self, backend):
        el = backend.get_focused_editable()
        assert el is not None and el["settable"] is True


class TestActionsAndWitness:
    def test_click_reports_witness_via_value_change(self, backend):
        mgr = desktop_uia.DesktopUIAManager(backend=backend)
        snap = mgr.snapshot(window_title="记事本")
        buttonIndex = next(
            el["index"] for el in snap["elements"] if el["name"] == "确定"
        )
        out = mgr.click_element(index=buttonIndex, window_title="记事本",
                                generation=snap["generation"])
        assert out["success"] is True
        assert out["action_result"]["effect"] == "confirmed"
        assert out["action_result"]["evidence"] == ["value_readback"]

    def test_set_value_readback(self, backend):
        mgr = desktop_uia.DesktopUIAManager(backend=backend)
        snap = mgr.snapshot(window_title="记事本")
        editIndex = next(el["index"] for el in snap["elements"] if el["name"] == "输入")
        out = mgr.set_value(value="hello", index=editIndex, window_title="记事本",
                            generation=snap["generation"])
        assert out["success"] is True
        assert out["value_readback"] == "hello"

    def test_missing_client_refuses_not_silently_succeeds(self):
        backend = AccessibilityBackendBase(None)
        with pytest.raises(RuntimeError):
            backend.walk({"title": "x"}, 10, 3)
        assert backend.is_available() is False


class TestRouteFollowsPlatform:
    def test_click_route_is_platform_specific(self, monkeypatch):
        """macOS/Linux 的语义动作 route 不得一律报 uia。"""
        from neurova.computer_use import platform as cu_platform

        for platformName, expected in (("macos", "accessibility"), ("linux", "atspi")):
            monkeypatch.setattr(cu_platform, "desktopPlatform", lambda p=platformName: p)
            backend = AccessibilityBackendBase(FakeAccessibilityClient())
            mgr = desktop_uia.DesktopUIAManager(backend=backend)
            snap = mgr.snapshot(window_title="记事本")
            buttonIndex = next(
                el["index"] for el in snap["elements"] if el["name"] == "确定"
            )
            out = mgr.click_element(index=buttonIndex, window_title="记事本",
                                    generation=snap["generation"])
            assert out["action_result"]["route"] == expected


class TestPlatformClasses:
    def test_wrong_host_is_not_available_even_with_client(self):
        """平台门在 backend 类上：Windows 主机不谎称 macOS/Linux 可用。"""
        assert MacAccessibilityBackend(FakeAccessibilityClient()).is_available() is False
        assert AtspiBackend(FakeAccessibilityClient()).is_available() is False

    def test_native_clients_degrade_honestly_on_windows(self):
        """原生 client 在非本平台 import 安全、available=False、枚举空表不炸。"""
        from neurova.computer_use.ax_native import AxNativeClient
        from neurova.computer_use.atspi_native import AtspiNativeClient

        for client in (AxNativeClient(), AtspiNativeClient()):
            assert client.available() is False
            assert client.listWindows(5) == []
            assert client.findWindow("x") is None
