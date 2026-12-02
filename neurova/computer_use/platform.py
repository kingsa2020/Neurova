"""桌面平台探测与三平台后端可用性（AD-6 单一事实源）。

Windows=UIA；macOS=AX（pyobjc ApplicationServices/Quartz/AppKit）；
Linux=AT-SPI2（pyatspi + DBus 总线）。
平台差异收拢到本模块；manager 只读三态结果并据此选后端，不自判平台。
"""

from __future__ import annotations

import importlib
import sys
from typing import Any, Dict


def desktopPlatform() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return "unknown"


def _probe(module_name: str) -> bool:
    try:
        importlib.import_module(module_name)
        return True
    except Exception:  # noqa: BLE001 — 缺库/平台不符都是读数，不是崩溃
        return False


def _state(
    available: bool,
    platform: str,
    reason: str,
    state: str = "",
) -> Dict[str, Any]:
    from neurova.computer_use.capability_state import (
        CAP_AVAILABLE,
        CAP_CONFIGURED_UNREACHABLE,
        CAP_NOT_CONFIGURED,
    )

    resolved = state or (CAP_AVAILABLE if available else CAP_NOT_CONFIGURED)
    return {
        "available": bool(available),
        "state": resolved,
        "platform": platform,
        "reason": reason,
    }


def _macos_trusted() -> bool:
    """macOS 辅助功能授权探针（AXIsProcessTrusted；失败按未授权）。"""
    try:
        import ApplicationServices  # type: ignore

        return bool(ApplicationServices.AXIsProcessTrusted())
    except Exception:  # noqa: BLE001
        return False


def _linux_bus_ok() -> bool:
    """AT-SPI 总线探针（Registry.getDesktop(0)；失败按不可达）。"""
    try:
        import pyatspi  # type: ignore

        pyatspi.Registry.getDesktop(0)
        return True
    except Exception:  # noqa: BLE001
        return False


def desktopBackendAvailability() -> Dict[str, Dict[str, Any]]:
    """三平台桌面语义后端三态（available / configured-unreachable / not-configured）。"""
    platform = desktopPlatform()
    return {
        "windows": _windows_state(platform == "windows"),
        "macos": _macos_state(platform == "macos"),
        "linux": _linux_state(platform == "linux"),
    }


def currentBackendAvailability() -> Dict[str, Any]:
    """当前平台的桌面语义后端状态（manager 选后端/报错文案的唯一取数口）。"""
    platform = desktopPlatform()
    states = desktopBackendAvailability()
    if platform in states:
        return states[platform]
    return _state(False, platform, f"未知平台 {platform!r}：没有可用的桌面语义后端")


def _windows_state(on_platform: bool) -> Dict[str, Any]:
    if not on_platform:
        return _state(False, "windows",
                      "Windows UIA 后端仅在 Windows 平台有意义（当前平台非 windows）")
    if _probe("uiautomation"):
        return _state(True, "windows", "uiautomation 可导入且平台匹配")
    return _state(False, "windows", "缺 uiautomation 库：pip install uiautomation")


def _macos_state(on_platform: bool) -> Dict[str, Any]:
    if not on_platform:
        return _state(False, "macos",
                      "macOS AX 后端仅在 macOS 平台有意义（当前平台非 macos）")
    if not (_probe("ApplicationServices") and _probe("AppKit") and _probe("Quartz")):
        return _state(
            False, "macos",
            "macOS AX 后端缺 pyobjc：pip install pyobjc-framework-ApplicationServices "
            "pyobjc-framework-Cocoa pyobjc-framework-Quartz",
        )
    if not _macos_trusted():
        from neurova.computer_use.capability_state import CAP_CONFIGURED_UNREACHABLE

        return _state(
            False, "macos",
            "macOS AX 后端未获辅助功能授权：系统设置 > 隐私与安全性 > 辅助功能，"
            "勾选启动本应用的宿主进程",
            state=CAP_CONFIGURED_UNREACHABLE,
        )
    return _state(True, "macos", "macOS AX 后端：pyobjc 可导入且辅助功能已授权")


def _linux_state(on_platform: bool) -> Dict[str, Any]:
    if not on_platform:
        return _state(False, "linux",
                      "Linux AT-SPI 后端仅在 Linux 平台有意义（当前平台非 linux）")
    if not _probe("pyatspi"):
        return _state(
            False, "linux",
            "Linux AT-SPI 后端缺 pyatspi（sudo apt install python3-pyatspi；"
            "AT-SPI 依赖 DBus 会话总线）",
        )
    if not _linux_bus_ok():
        from neurova.computer_use.capability_state import CAP_CONFIGURED_UNREACHABLE

        return _state(
            False, "linux",
            "Linux AT-SPI 后端总线不可达（检查 DBus 会话/AT_SPI_BUS_ADDRESS）",
            state=CAP_CONFIGURED_UNREACHABLE,
        )
    return _state(True, "linux", "Linux AT-SPI 后端：pyatspi 与 AT-SPI 总线可用")
