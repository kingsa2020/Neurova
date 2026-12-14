"""computer_shell 失败面：超时必须显式、可调、可诊断。

2026-12-14 面板事故：两分钟抓取脚本在默认 30s 被截断，`ComputerUseManager.shell`
丢掉 LocalExecutor 的 error/timed_out，工具层只回一句"工具执行失败"，模型与面板都
看不到"超时"。本文件钉住三件事：
1. 门面回传 timed_out + 明确 error；
2. computer_shell 接受 timeout 并把它传到底，失败时带 error/timed_out 与 terminal 载荷；
3. 工具 schema 真的暴露 timeout（否则模型没法传）。
"""

import os
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_managerShellReportsTimeoutExplicitly():
    """超时不再伪装成 returncode=-1 的哑失败。"""
    if os.name != "nt":
        pytest.skip("cmd/ping 语义只在 Windows 复现")
    from neurova.computer_use import (
        get_computer_use_manager,
        reset_computer_use_manager,
    )

    reset_computer_use_manager()
    try:
        manager = get_computer_use_manager()
        raw = await manager.shell("ping -n 6 127.0.0.1", timeout=1)
    finally:
        reset_computer_use_manager()

    assert raw.get("returncode") == -1, raw
    assert raw.get("timed_out") is True, raw
    assert "超时" in (raw.get("error") or ""), raw


class _FakeShellManager:
    """记录调用参数并返回预设超时形态。"""

    def __init__(self, raw):
        self.raw = raw
        self.calls = []

    async def shell(self, command, timeout=30, cwd=None, env=None):
        self.calls.append((command, timeout))
        return dict(self.raw)


@pytest.mark.asyncio
async def test_computerShellPassesTimeoutAndExposesFailure(monkeypatch):
    """timeout 必须到底；超时原因与终端载荷必须随结果/事件走。"""
    import neurova.computer_use as computerUse
    from neurova.tool_layers.computer_tools import ComputerToolsMixin

    fake = _FakeShellManager(
        {
            "returncode": -1,
            "stdout": "",
            "stderr": "",
            "runtime": "local",
            "timeout": 3,
            "timed_out": True,
            "error": "命令执行超时（3s），已终止进程树",
        }
    )
    monkeypatch.setattr(
        computerUse, "get_computer_use_manager", lambda: fake
    )

    emitted = {}

    async def _emit(tool_name, params, result, **kwargs):
        emitted.update(tool_name=tool_name, result=result, kwargs=kwargs)

    dummy = object.__new__(ComputerToolsMixin)
    dummy._agent = SimpleNamespace(workspace_path="", current_session_id=None)  # type: ignore[attr-defined]
    dummy._emit_computer_event = _emit  # type: ignore[attr-defined]

    result = await dummy._execute_computer_shell(
        {"command": "slow-cmd", "timeout": 3}
    )

    assert fake.calls == [("slow-cmd", 3)]
    assert result["success"] is False
    assert result.get("timed_out") is True
    assert "超时" in (result.get("error") or "")
    assert emitted["tool_name"] == "computer_shell"
    assert emitted["kwargs"].get("terminal") == {
        "command": "slow-cmd",
        "stdout": "",
        "stderr": "",
        "exit": -1,
    }


def test_computerShellSchemaAdvertisesTimeout():
    """schema 必须暴露 timeout，参数白名单必须放行它。"""
    from neurova.builtin_tools import _BUILTIN_SCHEMAS
    from neurova.tool_layers.computer_tools import _COMPUTER_TOOL_PARAM_KEYS

    properties = _BUILTIN_SCHEMAS["computer_shell"]["parameters"]["properties"]
    assert "timeout" in properties
    assert "timeout" in _COMPUTER_TOOL_PARAM_KEYS["computer_shell"]


@pytest.mark.asyncio
async def test_computerShellRejectsOutOfRangeTimeout(monkeypatch):
    """越界 timeout 显式拒绝，不静默钳制。"""
    import neurova.computer_use as computerUse
    from neurova.tool_layers.computer_tools import ComputerToolsMixin

    fake = _FakeShellManager({"returncode": 0, "stdout": "", "stderr": ""})
    monkeypatch.setattr(
        computerUse, "get_computer_use_manager", lambda: fake
    )

    async def _emit(tool_name, params, result, **kwargs):
        raise AssertionError("越界参数不应执行到事件广播")

    dummy = object.__new__(ComputerToolsMixin)
    dummy._agent = SimpleNamespace(workspace_path="", current_session_id=None)  # type: ignore[attr-defined]
    dummy._emit_computer_event = _emit  # type: ignore[attr-defined]

    result = await dummy._execute_computer_shell({"command": "x", "timeout": 0})
    assert "1..600" in (result.get("error") or "")
    assert fake.calls == []
