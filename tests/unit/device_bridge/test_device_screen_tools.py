# -*- coding: utf-8 -*-
"""§3.3-12 设备桥屏幕能力落地：screen_observe / screen_gesture / screen_capture。

协议词表已声明三项（移动端 Android/Harmony 已实现执行器），后端补齐三个
device_screen_* 工具映射、参数校验、schema/分派/权限/审批/后台闸覆盖。
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from neurova.builtin_tools import _BUILTIN_SCHEMAS, _NON_REPRODUCIBLE_TOOLS
from neurova.device_bridge.executor import TOOL_ACTIONS, executeDeviceTool
from neurova.device_bridge.governance import (
    ALWAYS_APPROVAL_ACTIONS,
    classify_device_risk,
    decide_device,
)
from neurova.device_bridge.router import BACKGROUND_UNSAFE_ACTIONS
from neurova.core.identity_context import set_request_user_id


class TestRegistration:
    def test_tool_actions_include_screen_family(self):
        assert TOOL_ACTIONS["device_screen_observe"] == "screen_observe"
        assert TOOL_ACTIONS["device_screen_gesture"] == "screen_gesture"
        assert TOOL_ACTIONS["device_screen_capture"] == "screen_capture"

    def test_schemas_declared(self):
        assert _BUILTIN_SCHEMAS["device_screen_observe"]["capability"]["readOnly"] is True
        assert _BUILTIN_SCHEMAS["device_screen_capture"]["capability"]["readOnly"] is True
        assert _BUILTIN_SCHEMAS["device_screen_gesture"]["capability"]["readOnly"] is False
        assert _BUILTIN_SCHEMAS["device_screen_gesture"]["parameters"]["required"] == ["op"]
        assert _BUILTIN_SCHEMAS["device_screen_observe"]["parameters"]["required"] == []
        assert _BUILTIN_SCHEMAS["device_screen_capture"]["parameters"]["required"] == []

    def test_dispatch_and_non_reproducible_and_system_permission(self):
        from neurova.skills.permissions import tool_category
        from neurova.tool_executor import ToolExecutor

        for name in ("device_screen_observe", "device_screen_gesture", "device_screen_capture"):
            method = ToolExecutor._builtin_dispatch[name]
            assert hasattr(ToolExecutor, method), name
            assert inspect.iscoroutinefunction(getattr(ToolExecutor, method)), name
            assert name in _NON_REPRODUCIBLE_TOOLS, name
            assert tool_category(name) == "system", name

    def test_background_unsafe_includes_screen_capture(self):
        for action in ("screen_observe", "screen_gesture", "screen_capture"):
            assert action in BACKGROUND_UNSAFE_ACTIONS, action


class TestGovernance:
    def test_screen_capture_requires_approval_and_high_risk(self):
        assert "screen_capture" in ALWAYS_APPROVAL_ACTIONS
        assert classify_device_risk("screen_capture") == "high"
        decision = decide_device("screen_capture", "full")
        assert decision["action"] == "require_approval"
        assert decision["risk"] == "high"

    def test_all_three_screen_tools_require_approval(self):
        for action in ("screen_observe", "screen_gesture", "screen_capture"):
            assert decide_device(action, "full")["action"] == "require_approval", action


class TestPayloadRouting:
    @pytest.fixture
    def fakeRouter(self, monkeypatch):
        captured = []

        class _Router:
            async def execute(self, **kwargs):
                captured.append(kwargs)
                return {"success": True, "action": kwargs.get("action"),
                        "data": {"ok": True}}

        monkeypatch.setattr(
            "neurova.device_bridge.executor.getDeviceBridgeRouter", lambda: _Router())
        return captured

    @pytest.mark.asyncio
    async def test_observe_and_capture_route(self, fakeRouter):
        set_request_user_id("u-screen")
        out = await executeDeviceTool("device_screen_observe", {"task_id": "t1"})
        assert out["success"] is True
        assert fakeRouter[-1] == {
            "user_id": "u-screen", "action": "screen_observe",
            "payload": {}, "task_id": "t1",
        }
        await executeDeviceTool("device_screen_capture", {"task_id": "t1"})
        assert fakeRouter[-1]["action"] == "screen_capture"
        assert fakeRouter[-1]["payload"] == {}

    @pytest.mark.asyncio
    async def test_gesture_payload_passthrough(self, fakeRouter):
        set_request_user_id("u-screen")
        await executeDeviceTool("device_screen_gesture", {
            "op": "tap", "x": 10, "y": 20, "task_id": "t1"})
        assert fakeRouter[-1]["action"] == "screen_gesture"
        assert fakeRouter[-1]["payload"] == {"op": "tap", "x": 10.0, "y": 20.0}

    @pytest.mark.parametrize("params,needle", [
        ({}, "op"),
        ({"op": "dance"}, "op"),
        ({"op": "tap", "x": 1}, "x/y"),
        ({"op": "swipe", "x1": 1, "y1": 2, "x2": 3}, "x1/y1/x2/y2"),
        ({"op": "type"}, "text"),
        ({"op": "click_ref"}, "ref"),
        ({"op": "set_text", "ref": "n1"}, "ref/text"),
    ])
    def test_invalid_gesture_payload_rejected(self, params, needle):
        set_request_user_id("u-screen")
        out = asyncio.run(executeDeviceTool("device_screen_gesture", params))
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "missing_params"
        assert needle in str(out["error"]["message"])

    def test_non_numeric_coordinate_rejected(self):
        set_request_user_id("u-screen")
        out = asyncio.run(executeDeviceTool(
            "device_screen_gesture", {"op": "tap", "x": "abc", "y": 2}))
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "missing_params"

    def test_missing_identity_refused_before_router(self, fakeRouter):
        from neurova.core.identity_context import clear_request_user_id

        clear_request_user_id()
        out = asyncio.run(executeDeviceTool("device_screen_observe", {}))
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "permission_required"
        assert fakeRouter == []


class TestRouterBackgroundGate:
    def test_screen_capture_refused_in_background(self, tmp_path, monkeypatch):
        from neurova.api import mobile_ws_ledger as wsledger
        from neurova.device_bridge.registry import (
            getDeviceBridgeRegistry,
            resetDeviceBridgeRegistry,
        )
        from neurova.device_bridge.router import getDeviceBridgeRouter, resetDeviceBridgeRouter

        monkeypatch.setenv("NEUROVA_DEVICE_BRIDGE_ENABLED", "1")
        wsledger.resetMobileWsLedger()
        resetDeviceBridgeRegistry()
        resetDeviceBridgeRouter()
        try:
            ledger = wsledger.MobileWsLedger(db_path=tmp_path / "ws.db")

            class _Raw:
                def __init__(self):
                    self.sent = []

                async def send_json(self, frame):
                    self.sent.append(frame)

            raw = _Raw()
            registry = getDeviceBridgeRegistry()
            registry.register("pair-bg", "u-bg",
                              wsledger.LedgerWs(raw, ledger, "pair-bg", 1))
            registry.updateHello("pair-bg", platform="android",
                                 capabilities=["screen_capture"], appState="background")
            monkeypatch.setattr(wsledger, "_ledger_instance", ledger)
            ledger.startTaskWindow("pair-bg", "t1", epoch=1)
            router = getDeviceBridgeRouter()
            out = asyncio.run(router.execute(
                user_id="u-bg", action="screen_capture", payload={}, task_id="t1"))
            assert out["success"] is False
            assert out["action_result"]["refusal_code"] == "background_unavailable"
            assert raw.sent == []
        finally:
            wsledger.resetMobileWsLedger()
            resetDeviceBridgeRegistry()
            resetDeviceBridgeRouter()
