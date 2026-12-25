# -*- coding: utf-8 -*-
"""RA-5/RA-6 被控端契约批：ACK 四态 + 分项 scope 授权 + 能力广告。

裁定（能力优先 + 向后兼容）：默认开放全部既有 scope（存量来宾/沙箱能力不降），
可按 scope 关闭（create_app allowedScopes / CLI --no-*）；/action 回带 ack_seq 与
status（applied/rejected_paused/rejected_permission/unsupported/failed），宿主据
ACK 映射 ActionResult；/capabilities 广告真实权限与缺失提示；宿主能力探针不再恒 True。
"""
from __future__ import annotations

import base64
import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from neurova.guest_agent.server import create_app


def _png(w=40, h=30):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, format="PNG")
    return buf.getvalue()


class FakeManager:
    def __init__(self):
        self.calls = []
        self.clicks = []
        self.clipboard = "clip-initial"

    def screenshot(self, region=None):
        self.calls.append(("screenshot", region))
        return _png(40, 30)

    def click_screenshot_point(self, x, y, button="left"):
        self.clicks.append((x, y, button))
        return True

    def type_text(self, text, interval=0.05):
        return True

    def scroll(self, x, y, v, h):
        return True

    async def shell(self, command, timeout=30, cwd=None, env=None):
        self.calls.append(("shell", command, timeout, cwd))
        return {"returncode": 0, "stdout": f"ran:{command}", "stderr": "", "timeout": timeout}

    def _getClipboardText(self):
        return self.clipboard

    def _setClipboardText(self, text):
        self.clipboard = str(text)
        return True

    def screen_metadata(self):
        return {"virtual_origin": (0, 0), "screen_size": (1920, 1080),
                "pixel_size": (1920, 1080), "scale": 1.0}


def _client(scopes=None):
    return TestClient(create_app(
        manager=FakeManager(), uia_manager=object(), token=None,
        allowUnauthenticated=True, allowedScopes=scopes,
    ))


class TestCapabilitiesAdvertisement:
    def test_capabilities_default_all_scopes(self):
        c = _client()
        out = c.get("/capabilities").json()
        assert out["success"] is True
        assert out["agent"] == "neurova-guest-agent"
        assert out["scopes"] == {
            "screenshot": True, "input": True, "shell": True, "clipboard": True,
        }
        assert out["missing_permissions_hint"] == []

    def test_capabilities_reflects_disabled_scopes_with_hints(self):
        c = _client(scopes=["screenshot"])
        out = c.get("/capabilities").json()
        assert out["scopes"]["screenshot"] is True
        assert out["scopes"]["input"] is False
        assert out["scopes"]["shell"] is False
        assert out["scopes"]["clipboard"] is False
        hints = out["missing_permissions_hint"]
        assert any("input" in h for h in hints)
        assert any("shell" in h for h in hints)


class TestAckAndScope:
    def test_applied_action_carries_ack_seq_and_status(self):
        c = _client()
        r1 = c.post("/action", json={"kind": "click", "params": {"x": 1, "y": 2}}).json()
        r2 = c.post("/action", json={"kind": "click", "params": {"x": 3, "y": 4}}).json()
        assert r1["success"] is True and r1["status"] == "applied"
        assert r2["success"] is True and r2["status"] == "applied"
        assert isinstance(r1["ack_seq"], int) and r2["ack_seq"] == r1["ack_seq"] + 1

    def test_scope_denied_returns_structured_result(self):
        c = _client(scopes=["screenshot"])
        out = c.post("/action", json={"kind": "click", "params": {"x": 1, "y": 2}}).json()
        assert out["success"] is False
        assert out["code"] == "scope_denied"
        assert out["status"] == "rejected_permission"
        assert out.get("missing_permission") == "input"

    def test_unknown_kind_status_unsupported(self):
        c = _client()
        out = c.post("/action", json={"kind": "teleport", "params": {}}).json()
        assert "error" in out and out["status"] == "unsupported"
        assert "teleport" in out["error"]

    def test_shell_and_clipboard_scopes_and_kinds(self):
        c = _client()
        sh = c.post("/action", json={"kind": "shell", "params": {"command": "echo hi"}}).json()
        assert sh["success"] is True and sh["status"] == "applied"
        assert sh["stdout"] == "ran:echo hi"
        cg = c.post("/action", json={"kind": "clipboard_get", "params": {}}).json()
        assert cg["success"] is True and cg["text"] == "clip-initial"
        cs = c.post("/action", json={"kind": "clipboard_set", "params": {"text": "new-clip"}}).json()
        assert cs["success"] is True
        assert c.post("/action", json={"kind": "clipboard_get", "params": {}}).json()["text"] == "new-clip"
        # 关闭 shell/clipboard 后按 scope 拒
        c2 = _client(scopes=["screenshot", "input"])
        denied = c2.post("/action", json={"kind": "shell", "params": {"command": "echo x"}}).json()
        assert denied["code"] == "scope_denied" and denied["missing_permission"] == "shell"
        deniedClip = c2.post("/action", json={"kind": "clipboard_set", "params": {"text": "x"}}).json()
        assert deniedClip["code"] == "scope_denied" and deniedClip["missing_permission"] == "clipboard"


class TestRemoteAckMapping:
    def test_remote_manager_exposes_ack_and_capabilities(self):
        from neurova.computer_use.remote_backend import (
            RemoteComputerUseManager,
            remoteActionOutcome,
        )

        class FakeClient:
            def __init__(self, response):
                self.response = response
                self.calls = []

            def action(self, kind, params=None):
                self.calls.append((kind, params or {}))
                return dict(self.response)

            def capabilities(self):
                return {"success": True, "scopes": {"screenshot": True, "input": False,
                                                    "shell": False, "clipboard": True},
                        "missing_permissions_hint": ["input: 未开放"]}

        applied = FakeClient({"success": True, "status": "applied", "ack_seq": 1})
        m = RemoteComputerUseManager(applied)
        assert m.click_screenshot_point(1, 2) is True
        assert m.lastActionStatus == "applied"
        outcome = remoteActionOutcome(m)
        assert outcome["effect"] == "confirmed" and outcome["route"] == "remote"
        assert "delivery_ack" in outcome["evidence"]

        denied = FakeClient({"success": False, "status": "rejected_permission",
                             "code": "scope_denied", "ack_seq": 2})
        m2 = RemoteComputerUseManager(denied)
        assert m2.click_screenshot_point(1, 2) is False
        outcome2 = remoteActionOutcome(m2)
        assert outcome2["effect"] == "refused"
        assert outcome2["refusal_code"] == "permission_required"
        assert outcome2["retry"] == "never"

        paused = FakeClient({"success": False, "status": "rejected_paused"})
        m3 = RemoteComputerUseManager(paused)
        m3.click_screenshot_point(1, 2)
        assert remoteActionOutcome(m3)["refusal_code"] == "desktop_paused"

        legacy = FakeClient({"success": True})
        m4 = RemoteComputerUseManager(legacy)
        m4.click_screenshot_point(1, 2)
        assert remoteActionOutcome(m4) is None  # 老来宾无 status：调用方走存量语义

        assert m.input_available() is False
        assert m.uia_available() is True
        assert m.capabilities()["missing_permissions_hint"] == ["input: 未开放"]

    @pytest.mark.asyncio
    async def test_host_click_maps_remote_ack_to_action_result(self, monkeypatch):
        from neurova.computer_use import bind_remote_desktop, unbind_remote_desktop
        from neurova.computer_use.remote_backend import RemoteComputerUseManager
        from neurova.tool_executor import ToolExecutor

        class FakeClient:
            def __init__(self, response):
                self.response = response

            def action(self, kind, params=None):
                return dict(self.response)

            def capabilities(self):
                return {"success": True, "scopes": {"screenshot": True, "input": True}}

        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = type("A", (), {"current_session_id": None})()

        async def fake_emit(self, *a, **k):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fake_emit)
        monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fake_emit)
        monkeypatch.setattr(
            "neurova.computer_use.actions.click_screenshot_point",
            lambda mgr, x, y, button="left": (
                {"success": True, "x": x, "y": y}
                if mgr.click_screenshot_point(x, y, button)
                else {"success": False, "error": "点击操作失败", "x": x, "y": y}
            ),
        )
        monkeypatch.setattr(
            "neurova.computer_use.get_computer_use_manager",
            lambda: __import__("neurova.computer_use", fromlist=["get_active_remote_desktop"]).get_active_remote_desktop(),
        )

        remote = RemoteComputerUseManager(FakeClient(
            {"success": True, "status": "applied", "ack_seq": 1}))
        token = bind_remote_desktop(remote)
        try:
            ok = await inst._execute_computer_click({"x": 1, "y": 2})
        finally:
            unbind_remote_desktop(token)
        assert ok["success"] is True
        assert ok["action_result"]["effect"] == "confirmed"
        assert ok["action_result"]["route"] == "remote"
        assert ok["action_result"]["evidence"] == ["delivery_ack"]

        remote2 = RemoteComputerUseManager(FakeClient(
            {"success": False, "status": "rejected_permission", "code": "scope_denied"}))
        token = bind_remote_desktop(remote2)
        try:
            denied = await inst._execute_computer_click({"x": 1, "y": 2})
        finally:
            unbind_remote_desktop(token)
        assert denied["success"] is False
        assert denied["action_result"]["effect"] == "refused"
        assert denied["action_result"]["refusal_code"] == "permission_required"
        assert denied["action_result"]["retry"] == "never"

    @pytest.mark.asyncio
    async def test_remote_open_carries_capabilities_and_hint(self, monkeypatch):
        from neurova.computer_use import remote_sessions

        class FakeSession:
            session_id = "sess-caps"
            base_url = "http://guest"
            token = "tok"
            created_at = 0.0
            manager = None

        class FakePool:
            def claim(self, owner):
                return FakeSession()

            def release(self, sid):
                pass

            def discard(self, sid):
                pass

        class FakeGuestClient:
            def __init__(self, *a, **k):
                pass

            def capabilities(self):
                return {"success": True, "scopes": {"screenshot": True, "input": False},
                        "missing_permissions_hint": ["input: 未开放"]}

            def close(self):
                pass

        monkeypatch.setattr(
            "neurova.computer_use.session_pool.get_default_desktop_pool", lambda: FakePool())
        monkeypatch.setattr("neurova.guest_agent.client.GuestAgentClient", FakeGuestClient)
        monkeypatch.setattr(
            "neurova.computer_use.remote_backend.RemoteComputerUseManager",
            lambda client, session_id="": type("M", (), {"session_id": session_id})(),
        )
        info = remote_sessions.openSession("alice")
        assert info["capabilities"]["input"] is False
        assert info["missing_permissions_hint"] == ["input: 未开放"]
        remote_sessions.resetForTest()
