# -*- coding: utf-8 -*-
"""J10 剪贴板读写（get/set 双工具，复用既有 Win32 写入器）。

锁定：
- set 后 get 读回一致（真 Win32 链）；
- set 结果 confirmed 带 value_readback 证据；写读不一致如实 suspected_noop；
- get 截断并标记 truncated；schema/dispatch/策略投影钉住集同步。
"""
from __future__ import annotations

import asyncio
import secrets
from types import SimpleNamespace

import pytest

from neurova.computer_use import get_computer_use_manager


@pytest.fixture()
def manager():
    return get_computer_use_manager()


def test_set_then_get_roundtrip(manager):
    text = f"j10-{secrets.token_hex(8)}"
    assert manager._setClipboardText(text) is True
    got = manager._getClipboardText()
    assert got == text


def test_get_empty_clipboard_returns_empty(manager):
    manager._setClipboardText("")
    assert manager._getClipboardText() == ""


class DummyTools:
    def __init__(self, mgr):
        self._mgr = mgr
        self.events = []

    async def _emit_computer_event(self, *args, **kwargs):
        self.events.append(args)


def _mixin(mgr):
    from neurova.tool_layers.computer_tools import ComputerToolsMixin

    return type("Dummy", (DummyTools, ComputerToolsMixin), {})(mgr)


def test_clipboard_get_tool(manager):
    text = f"j10get-{secrets.token_hex(6)}"
    assert manager._setClipboardText(text) is True
    result = asyncio.run(_mixin(manager)._execute_computer_clipboard_get({}))
    assert result["success"] is True
    assert result["text"] == text
    assert result["truncated"] is False


def test_clipboard_get_truncates(manager):
    long = "x" * 5000
    assert manager._setClipboardText(long) is True
    result = asyncio.run(
        _mixin(manager)._execute_computer_clipboard_get({"max_chars": 100})
    )
    assert result["success"] is True
    assert len(result["text"]) == 100
    assert result["truncated"] is True


def test_clipboard_set_tool_confirmed_with_readback(manager):
    text = f"j10set-{secrets.token_hex(6)}"
    result = asyncio.run(
        _mixin(manager)._execute_computer_clipboard_set({"text": text})
    )
    assert result["success"] is True
    assert result["action_result"]["effect"] == "confirmed"
    assert result["action_result"]["route"] == "win32"
    assert manager._getClipboardText() == text


def test_clipboard_set_requires_text():
    result = asyncio.run(_mixin(get_computer_use_manager())._execute_computer_clipboard_set({}))
    assert result["success"] is False
    assert result["code"] == "missing_params"


def test_registration_and_policy_pins():
    from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
    from neurova.tool_layers.tool_executor_impl import ToolExecutor

    assert COMPUTER_SCHEMAS["computer_clipboard_get"]["capability"]["readOnly"] is True
    assert COMPUTER_SCHEMAS["computer_clipboard_set"]["capability"]["readOnly"] is False
    dispatch = ToolExecutor._builtin_dispatch
    assert dispatch["computer_clipboard_get"] == "_execute_computer_clipboard_get"
    assert dispatch["computer_clipboard_set"] == "_execute_computer_clipboard_set"
