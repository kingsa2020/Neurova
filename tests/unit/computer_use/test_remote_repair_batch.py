# -*- coding: utf-8 -*-
"""§3.3 远程控制面修复批（独立于借鉴实现提交）。

覆盖：远程绑定下不发散到宿主（launch_app/window_control/type 语义；phone/local
guards）、远程隔离平面不受本机在场/租约拦住、guest 缺口的健康鉴权/审计/token
不下明文命令行、出口脱敏残留（WS terminal / 未核实台账 target / journal 结果）。
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest

from neurova.computer_use import bind_remote_desktop, unbind_remote_desktop
from neurova.tool_executor import ToolExecutor


class _FakeRemote:
    def __init__(self):
        self.calls = []
        self.lastActionAck = {}

    def action(self, kind, params=None):
        self.calls.append((kind, params or {}))
        return {"success": True, "status": "applied", "ack_seq": 1}


@pytest.fixture
def executor(monkeypatch):
    inst = ToolExecutor.__new__(ToolExecutor)
    inst._agent = MagicMock()
    inst._agent.current_session_id = "sess-fix"
    inst._agent.current_user_id = "alice"
    inst._record_desktop_audit = lambda *a, **k: None
    inst._realEmit = ToolExecutor._emit_computer_event

    async def fake_emit(self, *a, **k):
        return None

    monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fake_emit)
    monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fake_emit)
    yield inst


class TestRemotePlaneBypassesLocalPresenceAndLease:
    def test_actions_lane_skips_local_presence_when_remote_bound(self, monkeypatch):
        from neurova.computer_use import actions, delivery_policy, foreground_lease

        foreground_lease.resetForTest()
        monkeypatch.setattr(
            delivery_policy, "checkForeground",
            lambda *a, **k: {"allowed": False, "code": "user_control", "reason": "local busy"},
        )
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        remote = _FakeRemote()
        token = bind_remote_desktop(remote)
        try:
            with actions._holdDesktopLane("computer_click"):
                pass
        finally:
            unbind_remote_desktop(token)

    @pytest.mark.asyncio
    async def test_executor_skips_local_foreground_lease_when_remote_bound(
        self, executor, monkeypatch
    ):
        from neurova.computer_use import foreground_lease

        foreground_lease.resetForTest()
        assert foreground_lease.acquireForegroundLease("local-session") is not None
        seen = {}

        async def fakeClick(self, params):
            seen["ran"] = True
            return {"success": True}

        monkeypatch.setattr(ToolExecutor, "_execute_computer_click", fakeClick)
        monkeypatch.setattr(
            "neurova.computer_use.desktop_authorizer.authorizeSingle",
            lambda *a, **k: None,
        )
        remote = _FakeRemote()
        token = bind_remote_desktop(remote)
        try:
            out = await executor._execute_builtin_tool("computer_click", {"x": 1, "y": 2})
        finally:
            unbind_remote_desktop(token)
        assert seen.get("ran") is True, out
        assert out.get("success") is True


class TestRemoteToolsDoNotHitHost:
    @pytest.mark.asyncio
    async def test_launch_app_routes_to_remote(self, executor, monkeypatch):
        from neurova.computer_use import window_ops

        def trap(*a, **k):
            raise AssertionError("远程绑定下不得调用宿主 window_ops.launchExecutable")

        monkeypatch.setattr(window_ops, "launchExecutable", trap)
        remote = _FakeRemote()
        remote.launch_app = lambda name=None, executable=None, args=None, cwd=None: {
            "success": True, "target": "C:/remote/app.exe", "pid": 77}
        token = bind_remote_desktop(remote)
        try:
            out = await executor._execute_computer_launch_app({"executable": "C:/remote/app.exe"})
        finally:
            unbind_remote_desktop(token)
        assert out["success"] is True
        assert out["pid"] == 77
        assert out["action_result"]["route"] == "remote"

    @pytest.mark.asyncio
    async def test_window_control_routes_to_remote(self, executor, monkeypatch):
        from neurova.computer_use import window_ops

        def trap(*a, **k):
            raise AssertionError("远程绑定下不得调用宿主 window_ops.activateWindow")

        monkeypatch.setattr(window_ops, "activateWindow", trap)
        remote = _FakeRemote()

        class _Uia:
            def list_windows(self, limit=200):
                return {"success": True, "windows": [
                    {"hwnd": 1234, "title": "Guest Notepad", "pid": 9}]}

        executor._desktop_uia = lambda: _Uia()
        remote.window_control = lambda action, hwnd, rect=None: {
            "ok": True, "effect": "confirmed", "rect": [0, 0, 10, 10]}
        token = bind_remote_desktop(remote)
        try:
            out = await executor._execute_computer_window_control(
                {"action": "activate", "window_title": "Guest Notepad"})
        finally:
            unbind_remote_desktop(token)
        assert out["success"] is True
        assert out["hwnd"] == 1234

    @pytest.mark.asyncio
    async def test_type_skips_local_uia_semantic_when_remote_bound(
        self, executor, monkeypatch
    ):
        from neurova.computer_use import desktop_uia

        def trap(*a, **k):
            raise AssertionError("远程绑定下不得走宿主 UIA 语义写入")

        monkeypatch.setattr(
            desktop_uia, "get_desktop_uia_manager",
            lambda: type("M", (), {"type_text_semantic": staticmethod(trap)})(),
        )
        remote = _FakeRemote()
        remote.type_text = lambda text, interval=0.05: (remote.calls.append(("type", {"text": text})) or True)
        token = bind_remote_desktop(remote)
        try:
            out = await executor._execute_computer_type({"text": "hello"})
        finally:
            unbind_remote_desktop(token)
        assert out["success"] is True
        assert ("type", {"text": "hello"}) in remote.calls


class TestDesensitizationResidue:
    @pytest.mark.asyncio
    async def test_ws_terminal_payload_and_ledger_target_redacted(
        self, executor, monkeypatch
    ):
        from neurova.computer_use import verification_ledger
        from neurova.sync import session_sync_manager as ssm

        verification_ledger.resetForTest()
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        captured = []

        class _FakeSync:
            def register_or_create_session(self, **kwargs):
                return None

            async def broadcast_event(self, session_id, event):
                captured.append((session_id, event.payload))

        monkeypatch.setattr(ssm, "get_session_sync_manager", lambda: _FakeSync())
        result = {
            "success": True,
            "action_result": {"route": "global_input", "effect": "unverifiable",
                              "delivery": "foreground", "action_sent": True,
                              "retry": "reobserve"},
        }
        await executor._realEmit(
            executor, "computer_type", {"text": "typed-secret-xyz"}, result,
            terminal={"command": "sshpass -p s3cr3t ssh host", "stdout": "ok",
                      "stderr": "", "exit": 0},
        )
        # 直接走 terminal 的分支：computer_type 没有 terminal，用 shell 再发一次
        resultShell = {"success": True}
        await executor._realEmit(
            executor, "computer_shell", {"command": "sshpass -p s3cr3t ssh host"}, resultShell,
            terminal={"command": "sshpass -p s3cr3t ssh host", "stdout": "ok",
                      "stderr": "", "exit": 0},
        )
        blob = json.dumps([payload for _sid, payload in captured], ensure_ascii=False)
        assert "s3cr3t" not in blob, "terminal 载荷内联凭据必须打码"
        # 未核实台账 target 不回显键入文本
        entries = verification_ledger.listEntries("t1", "sess-fix")
        assert entries
        for entry in entries:
            assert "typed-secret-xyz" not in json.dumps(entry, ensure_ascii=False)

    def test_journal_result_sanitized_for_text_tools(self):
        from neurova.core.tool_call_journal import sanitizeResultForJournal

        for tool, result, secret in (
            ("computer_type", {"success": True, "text": "typed-secret"}, "typed-secret"),
            ("computer_shell", {"success": True, "stdout": "stdout-secret",
                                "stderr": "err-secret", "command": "cmd-secret"}, "secret"),
            ("computer_ssh_exec", {"success": True, "stdout": "ssh-secret"}, "ssh-secret"),
        ):
            sanitized = sanitizeResultForJournal(tool, dict(result))
            assert sanitized.get("result_redacted") is True, tool
            assert secret not in json.dumps(sanitized, ensure_ascii=False), tool
        # 普通工具原样保留
        plain = sanitizeResultForJournal("recall_history", {"success": True, "text": "keep"})
        assert plain["text"] == "keep" and "result_redacted" not in plain

    def test_ledger_target_helper_omits_typed_text(self):
        out = ToolExecutor._ledgerTarget("computer_type", {"text": "very-secret-text"})
        assert "very-secret-text" not in out
        assert ToolExecutor._ledgerTarget("computer_click", {"x": 1, "y": 2}) == "点击屏幕 (1, 2)"

class TestGuestGaps:
    def test_health_requires_auth_when_token_configured(self):
        from fastapi.testclient import TestClient

        from neurova.guest_agent.server import create_app as createGuestApp

        class _Mgr:
            pass

        app = createGuestApp(manager=_Mgr(), uia_manager=object(), token="s3cr3t")
        c = TestClient(app)
        assert c.get("/health").status_code == 401
        ok = c.get("/health", headers={"Authorization": "Bearer s3cr3t"})
        assert ok.status_code == 200 and ok.json()["ok"] is True

    def test_screenshot_region_is_cropped(self):
        import base64
        import io

        from fastapi.testclient import TestClient
        from PIL import Image as PILImage

        from neurova.guest_agent.server import create_app as createGuestApp

        buf = io.BytesIO()
        PILImage.new("RGB", (40, 30), "white").save(buf, format="PNG")
        png = buf.getvalue()

        class _Mgr:
            def screenshot(self, region=None):
                return png

        c = TestClient(createGuestApp(manager=_Mgr(), uia_manager=object(),
                                      allowUnauthenticated=True))
        out = c.post("/action", json={
            "kind": "screenshot",
            "params": {"region": {"x": 5, "y": 5, "width": 10, "height": 8}},
        }).json()
        assert out["success"] is True and out["status"] == "applied"
        img = PILImage.open(io.BytesIO(base64.b64decode(out["png_b64"])))
        assert img.size == (10, 8)
        assert out["region"] == {"x": 5, "y": 5, "width": 10, "height": 8}

    def test_remote_manager_full_duck_surface(self):
        import base64
        import io

        from PIL import Image as PILImage

        from neurova.computer_use.remote_backend import RemoteComputerUseManager

        buf = io.BytesIO()
        PILImage.new("RGB", (40, 30), "white").save(buf, format="PNG")
        png = buf.getvalue()

        class _Client:
            def __init__(self):
                self.calls = []

            def action(self, kind, params=None):
                self.calls.append((kind, params or {}))
                if kind == "screenshot":
                    return {"success": True, "status": "applied",
                            "png_b64": base64.b64encode(png).decode("ascii")}
                if kind == "clipboard_get":
                    return {"success": True, "status": "applied", "text": "remote-clip"}
                if kind == "clipboard_set":
                    return {"success": True, "status": "applied"}
                if kind == "shell":
                    return {"success": True, "status": "applied", "returncode": 0,
                            "stdout": "ok", "stderr": ""}
                if kind == "screen_metadata":
                    return {"success": True, "metadata": {
                        "virtual_origin": [0, 0], "pixel_size": [1280, 720], "scale": 1.0}}
                return {"success": True}

            def capabilities(self):
                return {"success": True, "scopes": {"screenshot": True, "input": True}}

        client = _Client()
        m = RemoteComputerUseManager(client)
        out = m.screenshot(region=(1, 2, 3, 4), all_screens=True)
        assert out and client.calls[-1][0] == "screenshot"
        assert client.calls[-1][1].get("region") == [1, 2, 3, 4]
        assert m._getClipboardText() == "remote-clip"
        assert m._setClipboardText("x") is True
        assert client.calls[-1] == ("clipboard_set", {"text": "x"})
        raw = __import__("asyncio").run(m.shell("echo hi"))
        assert raw["stdout"] == "ok"
        metrics = m._get_virtual_screen_metrics()
        assert metrics == (0, 0, 1280, 720)


class TestGuestAuditAndSandboxToken:
    def test_guest_action_writes_audit_log(self, caplog):
        import logging

        from fastapi.testclient import TestClient

        from neurova.guest_agent.server import create_app

        class _Mgr:
            def screenshot(self, region=None):
                return b"png"

        caplog.set_level(logging.INFO)
        client = TestClient(create_app(manager=_Mgr(), uia_manager=object(),
                                       token=None, allowUnauthenticated=True))
        client.post("/action", json={"kind": "screenshot", "params": {}})
        assert "[GUEST_AUDIT]" in caplog.text
        assert "kind=screenshot" in caplog.text
        assert "status=applied" in caplog.text

    def test_sandbox_token_uses_secret_file_and_is_cleaned(self, tmp_path):
        from neurova.computer_use.sandbox_provider import WindowsSandboxProvider

        launched = []

        def fake_runner(cmd):
            launched.append(cmd)
            return type("P", (), {"terminate": lambda self: None})()

        prov = WindowsSandboxProvider(runner=fake_runner)
        session = prov.create("u-token")
        wsbPath = launched[0][1]
        wsbText = open(wsbPath, encoding="utf-8").read()
        assert session.token not in wsbText
        assert "--token-file" in wsbText
        tokenDir = prov._tokenDirs[session.session_id]
        tokenFile = open(tokenDir + "/token.txt", encoding="utf-8").read()
        assert tokenFile == session.token
        prov.destroy(session)
        assert not __import__("os").path.exists(tokenDir), "token 临时目录必须随会话销毁"
        assert not __import__("os").path.exists(wsbPath)
