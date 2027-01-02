# -*- coding: utf-8 -*-
"""R3 动作速度三档 + 光标速度单源（input_defaults）契约。

红灯锚点（实现前应失败）：`input_defaults` 仅有三个默认常量，无封闭三档词表/
解析器；动作层、HTTP `/v1/computer/type`、guest agent 仍散落魔法数。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _isolateSpeed(monkeypatch, tmp_path):
    monkeypatch.delenv("NEUROVA_CU_ACTION_SPEED", raising=False)
    from neurova.core import app_settings as appSettings

    monkeypatch.setattr(
        appSettings, "_settings_path", lambda path=None: tmp_path / "app_settings.json"
    )
    yield


def _speedModule():
    from neurova.computer_use import input_defaults

    return input_defaults


class TestInputSpeedVocabulary:
    def testClosedTiersAndBalancedCompatibility(self):
        idf = _speedModule()
        assert idf.ACTION_SPEEDS == ("deliberate", "balanced", "fast")
        assert idf.DEFAULT_ACTION_SPEED == "balanced"
        assert set(idf.INPUT_PACING_BY_SPEED) == set(idf.ACTION_SPEEDS)

        balanced = idf.INPUT_PACING_BY_SPEED["balanced"]
        assert idf.DEFAULT_TYPE_INTERVAL_SECONDS == pytest.approx(0.01)
        assert idf.DEFAULT_KEY_INTERVAL_SECONDS == pytest.approx(0.05)
        assert idf.DEFAULT_DRAG_DURATION_SECONDS == pytest.approx(0.25)
        assert idf.DEFAULT_POINTER_MOVE_SECONDS == pytest.approx(0.0)
        assert balanced["type_interval_seconds"] == pytest.approx(0.01)
        assert balanced["key_interval_seconds"] == pytest.approx(0.05)
        assert balanced["drag_duration_seconds"] == pytest.approx(0.25)
        assert balanced["pointer_move_seconds"] == pytest.approx(0.0)
        assert idf.MIN_DRAG_DURATION_SECONDS == pytest.approx(0.05)

        pacing = idf.resolveInputPacing()
        assert pacing.speed == "balanced"
        assert pacing.source == "default"
        assert pacing.type_interval_seconds == pytest.approx(0.01)
        assert pacing.key_interval_seconds == pytest.approx(0.05)
        assert pacing.drag_duration_seconds == pytest.approx(0.25)
        assert pacing.pointer_move_seconds == pytest.approx(0.0)

        deliberate = idf.INPUT_PACING_BY_SPEED["deliberate"]
        fast = idf.INPUT_PACING_BY_SPEED["fast"]
        for key in (
            "type_interval_seconds",
            "key_interval_seconds",
            "drag_duration_seconds",
        ):
            assert deliberate[key] > balanced[key] > fast[key] > 0.0, key
        assert deliberate["pointer_move_seconds"] > 0.0
        assert balanced["pointer_move_seconds"] == 0.0
        assert fast["pointer_move_seconds"] == 0.0

    def testExplicitTierLookupRejectsUnknown(self):
        idf = _speedModule()
        pacing = idf.pacingForSpeed("Fast")
        assert pacing.speed == "fast"
        assert pacing.source == "explicit"
        with pytest.raises(ValueError):
            idf.pacingForSpeed("turbo")


class TestInputSpeedConfigSingleSource:
    def testEnvOverridesAndInvalidFallsBackHonestly(self, monkeypatch):
        idf = _speedModule()
        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "fast")
        fast = idf.resolveInputPacing()
        assert fast.speed == "fast" and fast.source == "env"
        assert fast.type_interval_seconds == pytest.approx(0.002)
        assert fast.key_interval_seconds == pytest.approx(0.01)
        assert fast.drag_duration_seconds == pytest.approx(0.10)
        assert fast.pointer_move_seconds == pytest.approx(0.0)

        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "deliberate")
        slow = idf.resolveInputPacing()
        assert slow.speed == "deliberate" and slow.source == "env"
        assert slow.type_interval_seconds == pytest.approx(0.06)
        assert slow.key_interval_seconds == pytest.approx(0.12)
        assert slow.drag_duration_seconds == pytest.approx(0.60)
        assert slow.pointer_move_seconds == pytest.approx(0.25)

        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "turbo")
        invalid = idf.resolveInputPacing()
        assert invalid.speed == "balanced" and invalid.source == "env_invalid"
        assert invalid.requested == "turbo"
        snapshot = idf.inputSpeedSnapshot()
        assert snapshot["speed"] == "balanced"
        assert snapshot["source"] == "env_invalid"
        assert snapshot["requested"] == "turbo"
        assert snapshot["env"] == "NEUROVA_CU_ACTION_SPEED"
        assert snapshot["setting"] == "advanced.computer_action_speed"
        assert snapshot["tiers"] == list(idf.ACTION_SPEEDS)
        assert snapshot["pacing"]["type_interval_seconds"] == pytest.approx(0.01)

    def testAppSettingsAndEnvPrecedence(self, monkeypatch):
        idf = _speedModule()
        from neurova.core import app_settings

        assert app_settings.ADVANCED_DEFAULTS["computer_action_speed"] == "balanced"
        app_settings.save_app_settings("advanced", {"computer_action_speed": "deliberate"})
        setting = idf.resolveInputPacing()
        assert setting.speed == "deliberate" and setting.source == "settings"
        assert setting.drag_duration_seconds == pytest.approx(0.60)

        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "fast")
        env = idf.resolveInputPacing()
        assert env.speed == "fast" and env.source == "env"

        monkeypatch.delenv("NEUROVA_CU_ACTION_SPEED", raising=False)
        app_settings.save_app_settings("advanced", {"computer_action_speed": "turbo"})
        invalid = idf.resolveInputPacing()
        assert invalid.speed == "balanced"
        assert invalid.source == "settings_invalid"
        assert invalid.requested == "turbo"

    def testSpeedTierDoesNotTouchModelOrProviderSelection(self, monkeypatch):
        idf = _speedModule()
        calls = []
        import neurova.llm.llm_router as llmRouter

        monkeypatch.setattr(
            llmRouter,
            "select_model_for_request",
            lambda *a, **k: calls.append(("select", a, k)),
        )
        for speed in idf.ACTION_SPEEDS:
            monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", speed)
            snapshot = idf.inputSpeedSnapshot()
            assert snapshot["speed"] == speed
            assert "model" not in snapshot and "provider" not in snapshot
        assert calls == []
        source = open(idf.__file__, "r", encoding="utf-8").read()
        for forbidden in ("select_model_for_request", "llm_router", "provider_id"):
            assert forbidden not in source, forbidden


class _RecordingActionManager:
    def __init__(self):
        self.calls = []

    def type_text(self, text, interval=0.01):
        self.calls.append(("type", text, interval))
        return True

    def press_key(self, key, repeat=1, interval=0.05):
        self.calls.append(("key", key, repeat, interval))
        return True

    def drag(self, sx, sy, ex, ey, duration=0.25, button="left"):
        self.calls.append(("drag", sx, sy, ex, ey, duration, button))
        return True


class TestInputSpeedConsumers:
    def testActionLayerResolvesTierWhenOmitted(self, monkeypatch):
        from neurova.computer_use import actions

        mgr = _RecordingActionManager()
        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "fast")
        assert actions.type_text(mgr, "hi", None)["success"] is True
        assert actions.press_key(mgr, "enter", 2, None)["success"] is True
        assert actions.drag(mgr, 1, 2, 3, 4, None)["success"] is True
        assert mgr.calls[0][0] == "type" and mgr.calls[0][1] == "hi"
        assert mgr.calls[0][2] == pytest.approx(0.002)
        assert mgr.calls[1][0] == "key" and mgr.calls[1][1] == "enter"
        assert mgr.calls[1][3] == pytest.approx(0.01)
        assert mgr.calls[2][0] == "drag"
        assert mgr.calls[2][5] == pytest.approx(0.10)

        mgr.calls.clear()
        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "deliberate")
        assert actions.type_text(mgr, "hi", None)["success"] is True
        assert actions.press_key(mgr, "enter", 1, None)["success"] is True
        assert actions.drag(mgr, 1, 2, 3, 4, None)["success"] is True
        assert mgr.calls[0][2] == pytest.approx(0.06)
        assert mgr.calls[1][3] == pytest.approx(0.12)
        assert mgr.calls[2][5] == pytest.approx(0.60)

        mgr.calls.clear()
        monkeypatch.delenv("NEUROVA_CU_ACTION_SPEED", raising=False)
        assert actions.type_text(mgr, "hi")["success"] is True
        assert actions.press_key(mgr, "enter")["success"] is True
        assert actions.drag(mgr, 1, 2, 3, 4)["success"] is True
        assert mgr.calls[0][2] == pytest.approx(0.01)
        assert mgr.calls[1][3] == pytest.approx(0.05)
        assert mgr.calls[2][5] == pytest.approx(0.25)

    @pytest.mark.asyncio
    async def testToolHandlersFollowTierAndExplicitOverrides(self, monkeypatch):
        from neurova.tool_layers.tool_executor_impl import ToolExecutor

        recorded = []
        mgr = _RecordingActionManager()
        recorded = mgr.calls

        async def fakeEmit(self, *args, **kwargs):
            return None

        async def fakeRefresh(self, *args, **kwargs):
            return None

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        monkeypatch.setattr(ToolExecutor, "_emit_action_refreshed_screenshot", fakeRefresh)
        monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: mgr)
        fakeUia = SimpleNamespace(type_text_semantic=lambda text: None)
        monkeypatch.setattr(
            "neurova.computer_use.desktop_uia.get_desktop_uia_manager", lambda: fakeUia
        )
        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = SimpleNamespace(current_session_id=None)

        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "fast")
        out = await inst._execute_computer_type({"text": "hi"})
        assert out["success"] is True
        assert recorded[-1] == ("type", "hi", pytest.approx(0.002))
        out = await inst._execute_computer_key({"key": "enter"})
        assert out["success"] is True
        assert recorded[-1][3] == pytest.approx(0.01)
        out = await inst._execute_computer_drag({
            "start_x": 1, "start_y": 2, "end_x": 30, "end_y": 40,
        })
        assert out["success"] is True
        assert recorded[-1][5] == pytest.approx(0.10)

        recorded.clear()
        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "deliberate")
        out = await inst._execute_computer_type({"text": "hi"})
        assert out["success"] is True and recorded[-1][2] == pytest.approx(0.06)
        out = await inst._execute_computer_key({"key": "enter"})
        assert out["success"] is True and recorded[-1][3] == pytest.approx(0.12)
        out = await inst._execute_computer_drag({
            "start_x": 1, "start_y": 2, "end_x": 30, "end_y": 40,
        })
        assert out["success"] is True and recorded[-1][5] == pytest.approx(0.60)

        recorded.clear()
        out = await inst._execute_computer_type({"text": "hi", "interval": 0.033})
        assert out["success"] is True and recorded[-1][2] == pytest.approx(0.033)
        out = await inst._execute_computer_key({"key": "enter", "interval": 0.022})
        assert out["success"] is True and recorded[-1][3] == pytest.approx(0.022)
        out = await inst._execute_computer_drag({
            "start_x": 1, "start_y": 2, "end_x": 30, "end_y": 40, "duration": 0.4,
        })
        assert out["success"] is True and recorded[-1][5] == pytest.approx(0.4)

    def testRemoteManagerResolvesTierWhenOmitted(self, monkeypatch):
        from neurova.computer_use.remote_backend import RemoteComputerUseManager

        seen = []

        class FakeClient:
            def action(self, kind, params=None):
                seen.append((kind, dict(params or {})))
                return {"success": True}

        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "fast")
        remote = RemoteComputerUseManager(FakeClient())
        assert remote.type_text("hi", None) is True
        assert remote.press_key("enter", 1, None) is True
        assert remote.drag(1, 2, 3, 4, None) is True
        assert seen[0] == ("type", {"text": "hi", "interval": pytest.approx(0.002)})
        assert seen[1] == ("key", {"key": "enter", "repeat": 1, "interval": pytest.approx(0.01)})
        assert seen[2][0] == "drag" and seen[2][1]["duration"] == pytest.approx(0.10)

    def testManagerClickAndDragApplyCursorSpeed(self, monkeypatch):
        from neurova.computer_use import ComputerUseManager

        clickCalls = []
        monkeypatch.setattr("pyautogui.click", lambda *a, **k: clickCalls.append((a, k)))
        mgr = ComputerUseManager()

        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "balanced")
        assert mgr.click(10, 20) is True
        assert clickCalls[-1] == ((10, 20), {"button": "left"})

        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "deliberate")
        assert mgr.click(10, 20) is True
        assert clickCalls[-1] == ((10, 20), {"button": "left", "duration": 0.25})

        moved = []
        monkeypatch.setattr(mgr, "convert_screenshot_point", lambda px, py: (px * 2, py * 2))
        monkeypatch.setattr("pyautogui.moveTo", lambda *a, **k: moved.append(("move", a, k)))
        monkeypatch.setattr("pyautogui.dragTo", lambda *a, **k: moved.append(("drag", a, k)))

        assert mgr.drag(10, 20, 30, 40, duration=None) is True
        assert moved[0] == ("move", (20, 40), {"duration": 0.25})
        assert moved[1][0] == "drag" and moved[1][1] == (60, 80)
        assert moved[1][2]["duration"] == pytest.approx(0.60)

        moved.clear()
        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "balanced")
        assert mgr.drag(10, 20, 30, 40, duration=0.2) is True
        assert moved[0] == ("move", (20, 40), {})
        assert moved[1][2]["duration"] == pytest.approx(0.2)

    def testAccessibilityFallbackUsesTierTypeInterval(self, monkeypatch):
        from neurova.computer_use.accessibility_base import AccessibilityBackendBase

        calls = []
        monkeypatch.setattr("pyautogui.write", lambda text, **kw: calls.append((text, kw)))
        backend = AccessibilityBackendBase.__new__(AccessibilityBackendBase)
        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "deliberate")
        assert backend.global_type("abc") is True
        assert calls[-1] == ("abc", {"interval": pytest.approx(0.06)})

    def testManualHttpTypeEndpointUsesTierWhenIntervalOmitted(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import computer as computer_api

        recorded = []

        class FakeManager:
            def type_text(self, text, interval=None):
                recorded.append((text, interval))
                return True

        app = FastAPI()
        app.include_router(computer_api.router, prefix="/api/v1/computer")
        app.dependency_overrides[computer_api.get_current_user] = lambda: {"user_id": "u1"}
        monkeypatch.setattr("neurova.api.endpoints.computer._get_manager", lambda: FakeManager())
        monkeypatch.setenv("NEUROVA_CU_ACTION_SPEED", "fast")
        with TestClient(app) as client:
            resp = client.post("/api/v1/computer/type", json={"text": "hello"})
            assert resp.status_code == 200, resp.text
            assert recorded[-1][0] == "hello"
            assert recorded[-1][1] == pytest.approx(0.002)
            resp = client.post(
                "/api/v1/computer/type", json={"text": "hello", "interval": 0.04}
            )
            assert resp.status_code == 200, resp.text
            assert recorded[-1][1] == pytest.approx(0.04)
