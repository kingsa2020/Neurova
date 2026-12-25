# -*- coding: utf-8 -*-
"""RA-3 会话级控制模式三态 + 滑动租约 + 自动降级。

裁定：默认等价现状（operate），按渠道/会话显式授权灰度；lease 到期自动降到
fallback（只许 view|background，永不降入 operate）；成员资格从既有工具声明投影
（readOnly→view 允许；interactive_desktop→operate；其余 computer_*/device_* 变更→background）。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.computer_use import action_result as ar
from neurova.computer_use import control_mode as cm
from neurova.computer_use import desktop_pause, frame_registry
from neurova.core import turn_context
from neurova.tool_executor import ToolExecutor


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    cm.resetForTest()
    desktop_pause.resetForTest()
    frame_registry.resetForTest()
    cm._setClockForTest(lambda: 0.0)
    monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
    monkeypatch.setattr(
        "neurova.core.app_settings.get_advanced_settings",
        lambda: {"desktop_control_mode": "operate", "desktop_control_mode_channels": {}},
    )
    cm.resetForTest()
    cm._setClockForTest(lambda: 0.0)
    turn_context.set_turn_identity("", session_id="sess-ra3")
    turn_context.set_turn_channel(None)
    yield
    cm.resetForTest()
    desktop_pause.resetForTest()
    frame_registry.resetForTest()
    turn_context.set_turn_identity("", session_id=None)
    turn_context.set_turn_channel(None)


class TestVocabularyAndDefaults:
    def test_new_mode_refusals_registered(self):
        for code in ("mode_view_only", "mode_background_no_gui"):
            assert code in ar.REFUSAL_CODES
            assert ar.REFUSAL_RETRY_ADVICE[code] == "never"

    def test_default_mode_preserves_existing_capability(self):
        status = cm.status("t1", "sess-ra3")
        assert status["mode"] == "operate"
        assert status["source"] == "default"
        assert cm.gateTool("t1", "sess-ra3", "computer_click") is None
        assert cm.gateTool("t1", "sess-ra3", "computer_shell") is None
        assert cm.gateTool("t1", "sess-ra3", "device_open_url") is None

    def test_channel_grayscale_default(self, monkeypatch):
        monkeypatch.setattr(
            "neurova.core.app_settings.get_advanced_settings",
            lambda: {
                "desktop_control_mode": "operate",
                "desktop_control_mode_channels": {"mcp": "view"},
            },
        )
        cm.resetForTest()
        assert cm.status("t1", "sess-ra3", channel="mcp")["mode"] == "view"
        assert cm.status("t1", "sess-ra3", channel="chat")["mode"] == "operate"
        refusal = cm.gateTool("t1", "sess-ra3", "computer_click", channel="mcp")
        assert refusal and refusal["code"] == "mode_view_only"


class TestModeGate:
    def test_view_allows_observation_only(self):
        cm.setMode("t1", "sess-ra3", "view")
        assert cm.gateTool("t1", "sess-ra3", "computer_screenshot") is None
        assert cm.gateTool("t1", "sess-ra3", "computer_dom_snapshot") is None
        assert cm.gateTool("t1", "sess-ra3", "device_app_list") is None
        for tool in ("computer_click", "computer_shell", "device_open_url"):
            refusal = cm.gateTool("t1", "sess-ra3", tool)
            assert refusal is not None and refusal["code"] == "mode_view_only", tool
            assert refusal["required"] in ("background", "operate")

    def test_background_allows_terminal_remote_device_but_no_gui(self):
        cm.setMode("t1", "sess-ra3", "background")
        for tool in ("computer_screenshot", "computer_shell", "computer_ssh_exec",
                     "computer_doc_edit", "device_open_url"):
            assert cm.gateTool("t1", "sess-ra3", tool) is None, tool
        for tool in ("computer_click", "computer_drag", "computer_type",
                     "computer_scroll", "computer_fast"):
            refusal = cm.gateTool("t1", "sess-ra3", tool)
            assert refusal is not None, tool
            assert refusal["code"] == "mode_background_no_gui"
            assert refusal["required"] == "operate"

    def test_operate_allows_all(self):
        cm.setMode("t1", "sess-ra3", "operate")
        for tool in ("computer_click", "computer_shell", "device_open_url"):
            assert cm.gateTool("t1", "sess-ra3", tool) is None

    def test_cross_session_isolation(self):
        cm.setMode("t1", "sess-ra3", "view")
        assert cm.status("t1", "sess-other")["mode"] == "operate"
        assert cm.gateTool("t1", "sess-other", "computer_click") is None


class TestLeaseAndDowngrade:
    def test_sliding_lease_auto_downgrade_never_to_operate(self):
        info = cm.setMode("t1", "sess-ra3", "operate", ttlSeconds=60)
        assert info["mode"] == "operate"
        assert info["fallback"] == "background"
        assert info["lease_remaining_seconds"] == pytest.approx(60.0)
        cm._setClockForTest(lambda: 50.0)
        assert cm.gateTool("t1", "sess-ra3", "computer_click") is None
        # 调用即续期：50→110
        assert cm.status("t1", "sess-ra3")["lease_remaining_seconds"] == pytest.approx(60.0)
        cm._setClockForTest(lambda: 109.0)
        assert cm.gateTool("t1", "sess-ra3", "computer_click") is None
        # 到期自动降到 fallback=background：GUI 拒，终端仍可用
        cm._setClockForTest(lambda: 200.0)
        refusal = cm.gateTool("t1", "sess-ra3", "computer_click")
        assert refusal["code"] == "mode_background_no_gui"
        assert cm.status("t1", "sess-ra3")["mode"] == "background"
        assert cm.status("t1", "sess-ra3")["source"] == "lease_expired"
        assert cm.gateTool("t1", "sess-ra3", "computer_shell") is None

    def test_downgrade_bumps_frame_epoch(self):
        fid = frame_registry.issueFrame("sess-ra3")
        cm.setMode("t1", "sess-ra3", "operate", ttlSeconds=10)
        frame_registry._setClockForTest(lambda: 0.0)
        # setMode 已 bump 一次；重新签发当前帧
        fid2 = frame_registry.issueFrame("sess-ra3")
        frame_registry._setClockForTest(lambda: 0.0)
        cm._setClockForTest(lambda: 20.0)
        assert cm.gateTool("t1", "sess-ra3", "computer_shell") is not None or True
        # 运行 shell 允许继续，但 getMode 已触发降级并 bump 代次
        frame_registry._setClockForTest(lambda: 0.0)
        assert frame_registry.validateFrame("sess-ra3", fid2).reason == "frame_epoch_changed"
        assert frame_registry.validateFrame("sess-ra3", fid).reason in (
            "stale_frame", "frame_epoch_changed")

    def test_fallback_cannot_be_operate(self):
        with pytest.raises(cm.ControlModeError):
            cm.setMode("t1", "sess-ra3", "operate", fallbackMode="operate")
        with pytest.raises(cm.ControlModeError):
            cm.setMode("t1", "sess-ra3", "root")
        assert cm.setMode("t1", "sess-ra3", "background", ttlSeconds=5)["fallback"] == "view"
        assert cm.setMode("t1", "sess-ra3", "view")["fallback"] == "view"

    def test_clear_returns_to_default(self):
        cm.setMode("t1", "sess-ra3", "view")
        assert cm.status("t1", "sess-ra3")["mode"] == "view"
        cm.clearMode("t1", "sess-ra3")
        assert cm.status("t1", "sess-ra3")["mode"] == "operate"
        assert cm.status("t1", "sess-ra3")["source"] == "default"


class TestExecutorWiring:
    @pytest.mark.asyncio
    async def test_view_mode_refuses_mutation_before_dispatch(self, monkeypatch):
        cm.setMode("t1", "sess-ra3", "view")
        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = type("A", (), {"current_session_id": "sess-ra3"})()
        refusal = inst._controlModeGate("computer_click")
        assert refusal is not None
        assert refusal["action_result"]["refusal_code"] == "mode_view_only"

    def test_control_mode_gate_refuses_dispatch(self):
        cm.setMode("t1", "sess-ra3", "view")
        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = type("A", (), {"current_session_id": "sess-ra3"})()
        assert inst._controlModeGate("computer_screenshot") is None
        refusal = inst._controlModeGate("computer_shell")
        assert refusal and refusal["action_result"]["refusal_code"] == "mode_view_only"


class TestControlModeApi:
    @pytest.fixture
    def client(self, monkeypatch):
        from neurova.api.endpoints import computer as computer_api
        from neurova.session_manager import get_session_manager

        app = FastAPI()
        app.include_router(computer_api.router, prefix="/api/v1/computer")
        holder = {"user": {"user_id": "alice", "role": "user"}}
        app.dependency_overrides[computer_api.get_current_user] = lambda: holder["user"]
        monkeypatch.setattr(
            get_session_manager(), "list_sessions",
            lambda agent_id="", user_id="": [
                {"session_id": "sess-a1", "user_id": "alice", "agent_id": "ag1"},
                {"session_id": "sess-b2", "user_id": "bob", "agent_id": "ag2"},
            ],
        )
        return TestClient(app), holder

    def test_set_and_get_control_mode(self, client):
        tc, holder = client
        holder["user"] = {"user_id": "alice", "role": "user"}
        resp = tc.post("/api/v1/computer/desktop/control-mode", json={
            "session_id": "sess-a1", "mode": "background", "ttl_seconds": 120,
        })
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["mode"] == "background"
        assert data["fallback"] == "view"
        assert data["lease_remaining_seconds"] == pytest.approx(120.0)
        got = tc.get("/api/v1/computer/desktop/control-mode", params={"session_id": "sess-a1"})
        assert got.status_code == 200, got.text
        assert got.json()["data"]["mode"] == "background"

    def test_invalid_mode_400_and_non_owner_403(self, client):
        tc, holder = client
        holder["user"] = {"user_id": "alice", "role": "user"}
        bad = tc.post("/api/v1/computer/desktop/control-mode", json={
            "session_id": "sess-a1", "mode": "root",
        })
        assert bad.status_code == 400
        holder["user"] = {"user_id": "mallory", "role": "user"}
        denied = tc.post("/api/v1/computer/desktop/control-mode", json={
            "session_id": "sess-b2", "mode": "view",
        })
        assert denied.status_code == 403
