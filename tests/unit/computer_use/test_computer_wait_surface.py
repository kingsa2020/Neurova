# -*- coding: utf-8 -*-
"""卡 B：computer_wait_surface 工具面接线。

判据：工具名册/归一化放行表/schema/分派表/模型可见面五处对账；kind 枚举与
desktop_uia.SURFACE_KINDS 单一事实源；观察工具不进前台租约；handler 参数透传。
"""

import pytest

from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
from neurova.builtin_tools import _BUILTIN_SCHEMAS
from neurova.computer_use.desktop_uia import SURFACE_KINDS
from neurova.tool_layers.computer_tools import (
    _COMPUTER_TOOL_PARAM_KEYS,
    COMPUTER_USE_TOOLS,
    normalize_computer_params,
)
from neurova.tool_layers.tool_executor_impl import ToolExecutor


class TestRegistration:
    def test_tool_registered_everywhere(self):
        assert "computer_wait_surface" in COMPUTER_USE_TOOLS
        assert "computer_wait_surface" in _COMPUTER_TOOL_PARAM_KEYS
        assert set(_COMPUTER_TOOL_PARAM_KEYS["computer_wait_surface"]) == {
            "kind", "window_title", "pid", "timeout_ms"}
        assert "computer_wait_surface" in _BUILTIN_SCHEMAS
        assert "computer_wait_surface" in COMPUTER_SCHEMAS
        assert "computer_wait_surface" in ToolExecutor._builtin_dispatch
        schema = COMPUTER_SCHEMAS["computer_wait_surface"]["parameters"]
        assert tuple(schema["properties"]["kind"]["enum"]) == SURFACE_KINDS

    def test_wait_surface_is_observation_not_write(self):
        from neurova.computer_use import foregroundDesktopTools

        assert "computer_wait_surface" not in foregroundDesktopTools()

    def test_params_are_normalized_to_int(self):
        cleaned = normalize_computer_params(
            "computer_wait_surface",
            {"kind": "menu", "pid": "42", "timeout_ms": "1500"},
        )
        assert cleaned == {"kind": "menu", "pid": 42, "timeout_ms": 1500}


class _FakeDesktop:
    def __init__(self):
        self.calls = []

    def wait_surface(self, kind, window_title=None, pid=None, timeout_ms=5000):
        self.calls.append((kind, window_title, pid, timeout_ms))
        return {
            "success": True,
            "matched": True,
            "kind": kind,
            "pid": pid or 4242,
            "surface": {"hwnd": 200, "kind": "menu", "title": "文件"},
            "waited_ms": 5,
        }


class TestHandler:
    @pytest.mark.asyncio
    async def test_handler_passes_params_and_emits(self, monkeypatch):
        inst = ToolExecutor.__new__(ToolExecutor)
        fake = _FakeDesktop()
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: fake)

        emitted = []

        async def fakeEmit(self, tool_name, params, result, screenshot_base64=None):
            emitted.append((tool_name, result))

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)

        out = await inst._execute_computer_wait_surface(
            {"kind": "menu", "window_title": "记事本", "pid": "42", "timeout_ms": "1000"}
        )

        assert out["matched"] is True
        assert fake.calls == [("menu", "记事本", 42, 1000)]
        assert emitted and emitted[0][0] == "computer_wait_surface"
