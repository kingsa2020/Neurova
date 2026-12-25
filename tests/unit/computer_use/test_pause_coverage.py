# -*- coding: utf-8 -*-
"""RA-4 急停覆盖面：暂停只停 Agent 变更控制，观察类/人工手动面照常。

覆盖：computer_shell / computer_ssh_exec / device_* / remote_exec 分派在暂停位
激活时拒绝新调用；computer_screenshot / computer_dom_snapshot / device_clipboard_read
等观察面不受影响；在途任务不被强杀（只拦新调用）。
"""
from __future__ import annotations

import asyncio

import pytest

from neurova.computer_use import desktop_pause as dp
from neurova.tool_executor import ToolExecutor


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    dp.resetForTest()
    monkeypatch.setattr(
        "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
    )
    from neurova.core.turn_context import set_turn_identity

    set_turn_identity("", session_id="sess-ra4")
    yield
    dp.resetForTest()
    set_turn_identity("", session_id=None)


def _executor():
    import threading
    from collections import OrderedDict

    inst = ToolExecutor.__new__(ToolExecutor)
    inst._retryLedgerLock = threading.RLock()
    inst._retryLedger = OrderedDict()
    return inst


class TestPauseGateSurface:
    def test_mutation_tools_refused_when_paused(self):
        dp.pauseSession("t1", "sess-ra4", "alice")
        inst = _executor()
        for tool in ("computer_shell", "computer_ssh_exec", "device_open_url",
                     "device_clipboard_write", "computer_click", "computer_fast"):
            refusal = inst._desktopPauseGate(tool)
            assert refusal is not None, tool
            assert refusal["success"] is False
            assert refusal["action_result"]["refusal_code"] == "desktop_paused"
            assert refusal["action_result"]["retry"] == "never"

    def test_observation_tools_still_allowed_when_paused(self):
        dp.pauseSession("t1", "sess-ra4", "alice")
        inst = _executor()
        for tool in ("computer_screenshot", "computer_dom_snapshot",
                     "computer_wait", "computer_status",
                     "device_clipboard_read", "device_app_list"):
            assert inst._desktopPauseGate(tool) is None, tool

    def test_other_session_not_blocked(self):
        dp.pauseSession("t1", "sess-ra4", "alice")
        from neurova.core.turn_context import set_turn_identity

        set_turn_identity("", session_id="sess-other")
        try:
            assert _executor()._desktopPauseGate("computer_shell") is None
        finally:
            set_turn_identity("", session_id="sess-ra4")

    def test_tenant_emergency_stop_blocks_all_sessions(self):
        dp.pauseAll("t1", "admin")
        from neurova.core.turn_context import set_turn_identity

        set_turn_identity("", session_id="sess-another")
        try:
            refusal = _executor()._desktopPauseGate("computer_shell")
            assert refusal is not None
            assert refusal["action_result"]["refusal_code"] == "desktop_paused"
        finally:
            set_turn_identity("", session_id="sess-ra4")


class TestExecutorPauseWiring:
    @pytest.mark.asyncio
    async def test_execute_builtin_shell_refused_before_dispatch(self, monkeypatch):
        dp.pauseSession("t1", "sess-ra4", "alice")
        inst = _executor()
        inst._agent = type("A", (), {"current_session_id": "sess-ra4"})()

        async def fake_emit(self, *a, **k):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fake_emit)

        async def trap(self, params):
            raise AssertionError("暂停期间变更类工具不得进入执行体")

        monkeypatch.setattr(ToolExecutor, "_execute_computer_shell", trap)
        out = await inst._execute_builtin_tool("computer_shell", {"command": "echo hi"})
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "desktop_paused"

    def test_resume_restores(self):
        dp.pauseSession("t1", "sess-ra4", "alice")
        assert _executor()._desktopPauseGate("computer_shell") is not None
        dp.resumeSession("t1", "sess-ra4")
        assert _executor()._desktopPauseGate("computer_shell") is None


class TestDeviceAndRemoteLayers:
    def test_device_executor_refuses_when_paused(self):
        from neurova.device_bridge.executor import executeDeviceTool

        dp.pauseSession("t1", "sess-ra4", "alice")
        out = asyncio.run(executeDeviceTool("device_open_url", {"url": "https://example.com"}))
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "desktop_paused"

    def test_remote_dispatch_refuses_when_paused(self):
        from neurova.remote_exec.dispatch import dispatchRemoteCall
        from neurova.remote_exec.registry import RemoteEndpoint

        dp.pauseSession("t1", "sess-ra4", "alice")
        called = []

        def executor(params):
            called.append(params)
            return {"ok": True}

        endpoint = RemoteEndpoint(endpointId="e-ra4", kind="ssh", name="ssh:x:22")
        events = []
        result = dispatchRemoteCall(
            toolName="computer_ssh_exec",
            params={"command": "uptime"},
            endpoint=endpoint,
            executor=executor,
            onEvent=lambda name, payload: events.append((name, payload)),
        )
        assert called == [], "暂停期间 remote_exec 分派不得调用执行体"
        assert result.ok is False
        assert result.executed is False
        assert result.phase == "paused"
        assert result.retryable is False
        assert "desktop_paused" in (result.error or "")
        assert events and events[-1][0] == "remote_dispatch_result"
