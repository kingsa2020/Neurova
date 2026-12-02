# -*- coding: utf-8 -*-
"""AD-6（agent-desktop 对照工单后置项拍板立项）· 三平台适配骨架（第一期）。

Windows 已实证（UIA）；macOS AX / Linux AT-SPI 本轮交付**结构化骨架**：
平台探测单一源 + 三态可用性 + 预留 backend（诚实 NotImplemented）+ 真机待办登记。
不谎称支持——非 Windows 的 reason 必须指明平台与缺什么。
"""

import pytest

from neurova.computer_use import desktop_uia, platform as cu_platform


class TestPlatformDetection:
    def test_platform_names(self, monkeypatch):
        for raw, name in (("win32", "windows"), ("darwin", "macos"),
                          ("linux", "linux"), ("freebsd12", "unknown")):
            monkeypatch.setattr(cu_platform.sys, "platform", raw)
            assert cu_platform.desktopPlatform() == name

    def test_availability_three_states_on_windows_host(self, monkeypatch):
        """本机（Windows）：windows=available，macos/linux=not_configured 且 reason 指明平台。"""
        monkeypatch.setattr(cu_platform.sys, "platform", "win32")
        states = cu_platform.desktopBackendAvailability()
        assert states["windows"]["state"] == "available"
        for plat in ("macos", "linux"):
            assert states[plat]["state"] == "not-configured", states[plat]
            assert plat in states[plat]["reason"], f"{plat} 的 reason 必须点名平台"

    def test_macos_state_demands_pyobjc(self, monkeypatch):
        monkeypatch.setattr(cu_platform.sys, "platform", "darwin")
        states = cu_platform.desktopBackendAvailability()
        assert states["macos"]["state"] == "not-configured"
        assert "ApplicationServices" in states["macos"]["reason"] or "pyobjc" in states["macos"]["reason"]

    def test_linux_state_demands_atspi(self, monkeypatch):
        monkeypatch.setattr(cu_platform.sys, "platform", "linux")
        states = cu_platform.desktopBackendAvailability()
        assert states["linux"]["state"] == "not-configured"
        assert "AT-SPI" in states["linux"]["reason"] or "pyatspi" in states["linux"]["reason"]


class TestAvailabilitySingleSource:
    def test_desktop_uia_availability_derives_from_platform_module(self, monkeypatch):
        """desktop_uia.availabilityDetail 必须从 platform 单源派生（不再自判 os.name）。"""
        monkeypatch.setattr(cu_platform.sys, "platform", "darwin")
        detail = desktop_uia.availabilityDetail()
        states = cu_platform.desktopBackendAvailability()
        assert detail == states["windows"], "desktop_uia 必须取 platform 单源的 windows 位"
        assert detail["available"] is False
        assert "windows" in detail["reason"]

    def test_windows_path_unchanged(self, monkeypatch):
        monkeypatch.setattr(cu_platform.sys, "platform", "win32")
        detail = desktop_uia.availabilityDetail()
        assert detail["available"] is True and detail["platform"] == "windows"
        assert desktop_uia.is_available() is detail["available"]


class TestImplementedBackendStates:
    """macOS/Linux 已从骨架转实现：库+权限/总线都就绪才 available。"""

    def test_macos_trusted_is_available(self, monkeypatch):
        monkeypatch.setattr(cu_platform.sys, "platform", "darwin")
        monkeypatch.setattr(cu_platform, "_probe", lambda name: True)
        monkeypatch.setattr(cu_platform, "_macos_trusted", lambda: True)
        state = cu_platform.desktopBackendAvailability()["macos"]
        assert state["available"] is True and state["state"] == "available"

    def test_macos_untrusted_is_configured_unreachable(self, monkeypatch):
        monkeypatch.setattr(cu_platform.sys, "platform", "darwin")
        monkeypatch.setattr(cu_platform, "_probe", lambda name: True)
        monkeypatch.setattr(cu_platform, "_macos_trusted", lambda: False)
        state = cu_platform.desktopBackendAvailability()["macos"]
        assert state["available"] is False
        assert state["state"] == "configured-unreachable"
        assert "辅助功能" in state["reason"]

    def test_linux_bus_ready_is_available(self, monkeypatch):
        monkeypatch.setattr(cu_platform.sys, "platform", "linux")
        monkeypatch.setattr(cu_platform, "_probe", lambda name: True)
        monkeypatch.setattr(cu_platform, "_linux_bus_ok", lambda: True)
        state = cu_platform.desktopBackendAvailability()["linux"]
        assert state["available"] is True and state["state"] == "available"

    def test_linux_bus_down_is_configured_unreachable(self, monkeypatch):
        monkeypatch.setattr(cu_platform.sys, "platform", "linux")
        monkeypatch.setattr(cu_platform, "_probe", lambda name: True)
        monkeypatch.setattr(cu_platform, "_linux_bus_ok", lambda: False)
        state = cu_platform.desktopBackendAvailability()["linux"]
        assert state["available"] is False
        assert state["state"] == "configured-unreachable"
        assert "总线" in state["reason"]

    def test_current_backend_follows_platform(self, monkeypatch):
        monkeypatch.setattr(cu_platform.sys, "platform", "darwin")
        assert cu_platform.currentBackendAvailability()["platform"] == "macos"
        monkeypatch.setattr(cu_platform.sys, "platform", "win32")
        assert cu_platform.currentBackendAvailability()["platform"] == "windows"


class TestManagerSelectsPlatformBackend:
    """manager 只经 platform 单源选后端，不自己判平台。"""

    def test_selects_macos_backend(self, monkeypatch):
        from neurova.computer_use import backends_macos

        class FakeMac:
            def is_available(self):
                return True

        monkeypatch.setattr(cu_platform, "desktopPlatform", lambda: "macos")
        monkeypatch.setattr(
            cu_platform, "currentBackendAvailability",
            lambda: {"available": True, "reason": "ok", "platform": "macos"},
        )
        monkeypatch.setattr(backends_macos, "MacAccessibilityBackend", FakeMac)
        backend = desktop_uia.DesktopUIAManager._create_real_backend()
        assert isinstance(backend, FakeMac)

    def test_selects_linux_backend(self, monkeypatch):
        from neurova.computer_use import backends_linux

        class FakeLinux:
            def is_available(self):
                return True

        monkeypatch.setattr(cu_platform, "desktopPlatform", lambda: "linux")
        monkeypatch.setattr(
            cu_platform, "currentBackendAvailability",
            lambda: {"available": True, "reason": "ok", "platform": "linux"},
        )
        monkeypatch.setattr(backends_linux, "AtspiBackend", FakeLinux)
        backend = desktop_uia.DesktopUIAManager._create_real_backend()
        assert isinstance(backend, FakeLinux)

    def test_unavailable_platform_returns_none(self, monkeypatch):
        monkeypatch.setattr(cu_platform, "desktopPlatform", lambda: "linux")
        monkeypatch.setattr(
            cu_platform, "currentBackendAvailability",
            lambda: {"available": False, "reason": "缺 pyatspi", "platform": "linux"},
        )
        assert desktop_uia.DesktopUIAManager._create_real_backend() is None


class TestManagerSelectsWindowsBackend:
    def test_windows_backend_with_available_method_is_accepted(self, monkeypatch):
        """Windows 后端的历史接口是 available()（非 is_available）——manager 必须认。"""
        from neurova.computer_use import desktop_uia

        class FakeWin:
            def available(self):
                return True

        monkeypatch.setattr(cu_platform, "desktopPlatform", lambda: "windows")
        monkeypatch.setattr(
            cu_platform, "currentBackendAvailability",
            lambda: {"available": True, "reason": "ok", "platform": "windows"},
        )
        monkeypatch.setattr(desktop_uia, "UiautomationBackend", FakeWin)
        backend = desktop_uia.DesktopUIAManager._create_real_backend()
        assert isinstance(backend, FakeWin)


class TestReservedBackends:
    def test_reserved_backends_honest_on_wrong_host(self):
        """预留 backend 在非本平台必须 available=False（不谎称可用）。"""
        from neurova.computer_use.backends_macos import MacAccessibilityBackend
        from neurova.computer_use.backends_linux import AtspiBackend

        assert MacAccessibilityBackend().is_available() is False
        assert AtspiBackend().is_available() is False

    def test_unavailable_backend_actions_fail_honestly(self):
        """依赖/权限未就绪时动作抛 RuntimeError（不是静默假成功）。"""
        from neurova.computer_use.backends_macos import MacAccessibilityBackend

        b = MacAccessibilityBackend()
        with pytest.raises(RuntimeError, match="不可用"):
            b.walk({}, 10, 5)
        with pytest.raises(RuntimeError, match="不可用"):
            b.set_value({}, "x")

    def test_manager_refuses_on_macos_with_platform_reason(self, monkeypatch):
        """macOS 语义快照：拒绝且 reason 点名平台（不是笼统 unsupported）。"""
        monkeypatch.setattr(cu_platform.sys, "platform", "darwin")
        mgr = desktop_uia.DesktopUIAManager(backend=None)
        out = mgr.snapshot()
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "unsupported_method"
        assert "macOS" in out["error"] or "macos" in out["error"]
