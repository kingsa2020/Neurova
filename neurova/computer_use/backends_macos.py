# -*- coding: utf-8 -*-
"""macOS AX 语义后端。

平台差异在 `ax_native.AxNativeClient`（pyobjc ApplicationServices/Quartz/AppKit）；
本类与 Windows UiautomationBackend 同面，manager/工具层不感知平台。

可用性单源在 `platform.desktopBackendAvailability()["macos"]`（含辅助功能授权）；
非 macOS / 缺 pyobjc / 未授权时 `is_available()=False`，动作抛 RuntimeError 而不是
静默假成功。真机 live-verify 需 macOS fixture（本仓 CI 无 macOS 机）。
"""

from __future__ import annotations

from typing import Any

from neurova.computer_use.accessibility_base import AccessibilityBackendBase
from neurova.computer_use.platform import desktopBackendAvailability


class MacAccessibilityBackend(AccessibilityBackendBase):
    def __init__(self, client: Any = None):
        if client is None:
            from neurova.computer_use.ax_native import AxNativeClient

            client = AxNativeClient()
        super().__init__(client)

    def is_available(self) -> bool:
        try:
            state = desktopBackendAvailability()["macos"]["available"]
        except Exception:  # noqa: BLE001
            state = False
        return bool(state) and super().is_available()
