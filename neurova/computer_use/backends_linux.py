# -*- coding: utf-8 -*-
"""Linux AT-SPI2 语义后端。

平台差异在 `atspi_native.AtspiNativeClient`（pyatspi）；本类与 Windows
UiautomationBackend 同面。AT-SPI 应用口径：真实 pid 可用则用，否则用
crc32(app.name) 作稳定合成 pid（窗口行 pid 即该值）。

可用性单源在 `platform.desktopBackendAvailability()["linux"]`（库 + 总线）；
非 Linux / 缺 pyatspi / 总线不可达时 `is_available()=False`，动作抛 RuntimeError。
真机 live-verify 需 Linux 桌面 fixture（Wayland/X11 各自验证）。
"""

from __future__ import annotations

from typing import Any

from neurova.computer_use.accessibility_base import AccessibilityBackendBase
from neurova.computer_use.platform import desktopBackendAvailability


class AtspiBackend(AccessibilityBackendBase):
    def __init__(self, client: Any = None):
        if client is None:
            from neurova.computer_use.atspi_native import AtspiNativeClient

            client = AtspiNativeClient()
        super().__init__(client)

    def is_available(self) -> bool:
        try:
            state = desktopBackendAvailability()["linux"]["available"]
        except Exception:  # noqa: BLE001
            state = False
        return bool(state) and super().is_available()
