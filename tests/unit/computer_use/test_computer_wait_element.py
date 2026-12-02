# -*- coding: utf-8 -*-
"""P1-1：computer_wait_element 语义控件等待（UIA/AX/AT-SPI 同一快照面）。"""

import pytest

from neurova.tool_layers import computer_tools
from neurova.tool_layers.tool_executor_impl import ToolExecutor


class FakeDesktop:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.calls = 0

    def snapshot(self, *args, **kwargs):
        self.calls += 1
        index = min(self.calls - 1, len(self.snapshots) - 1)
        return self.snapshots[index]


@pytest.fixture()
def executor(monkeypatch):
    inst = ToolExecutor.__new__(ToolExecutor)

    async def fakeEmit(self, tool_name, params, result, screenshot_base64=None):
        return None

    monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)

    async def fastSleep(_delay):
        return None

    monkeypatch.setattr(computer_tools.asyncio, "sleep", fastSleep)
    return inst


class TestWaitElement:
    @pytest.mark.asyncio
    async def test_matches_after_polling(self, executor, monkeypatch):
        desktop = FakeDesktop([
            {"success": True, "elements": []},
            {"success": True, "elements": [
                {"role": "button", "name": "OK", "index": 1},
            ]},
        ])
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: desktop)
        out = await executor._execute_computer_wait_element({
            "role": "button", "name": "OK", "timeout_ms": 1000,
            "poll_interval_ms": 100,
        })
        assert out["success"] is True and out["matched"] is True
        assert out["element"]["name"] == "OK"

    @pytest.mark.asyncio
    async def test_absent_is_immediate(self, executor, monkeypatch):
        desktop = FakeDesktop([{"success": True, "elements": []}])
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: desktop)
        out = await executor._execute_computer_wait_element({
            "role": "dialog", "expect": "absent", "timeout_ms": 0,
        })
        assert out["matched"] is True and out["present"] is False

    @pytest.mark.asyncio
    async def test_timeout_keeps_last_error(self, executor, monkeypatch):
        desktop = FakeDesktop([{"success": False, "error": "窗口未找到"}])
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: desktop)
        out = await executor._execute_computer_wait_element({
            "role": "button", "timeout_ms": 0,
        })
        assert out["success"] is True and out["matched"] is False
        assert out["wait_timed_out"] is True
        assert "窗口未找到" in out["last_error"]

    @pytest.mark.asyncio
    async def test_missing_target_is_usage_error(self, executor):
        out = await executor._execute_computer_wait_element({})
        assert out["success"] is False and out["code"] == "missing_params"


class TestRegistration:
    def test_registered_everywhere(self):
        from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
        from neurova.builtin_tools import _BUILTIN_SCHEMAS
        from neurova.tool_layers.computer_tools import (
            _COMPUTER_TOOL_PARAM_KEYS,
            COMPUTER_USE_TOOLS,
        )

        assert "computer_wait_element" in COMPUTER_USE_TOOLS
        assert "computer_wait_element" in _COMPUTER_TOOL_PARAM_KEYS
        assert "computer_wait_element" in _BUILTIN_SCHEMAS
        assert "computer_wait_element" in COMPUTER_SCHEMAS
        assert "computer_wait_element" in ToolExecutor._builtin_dispatch
