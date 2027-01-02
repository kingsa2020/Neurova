# -*- coding: utf-8 -*-
"""R3 guide 模式实时流核对：AS-6 拒变更动作 `mode_guide_only`，标注/overlay 允许。

红灯锚点（实现前应失败）：缺 session 级 guide + 实时 overlay 的组合判据；
WS provider 的 `computer_overlay` 函数调用在 guide 下须走 applyOverlay 而非被 AS-6 拒。
"""
from __future__ import annotations

import json

import pytest


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    from neurova.computer_use import control_mode, desktop_pause, frame_cache, physical_takeover
    from neurova.computer_use import realtime_host, realtime_windows
    from neurova.core import cancel_token

    control_mode.resetForTest()
    desktop_pause.resetForTest()
    physical_takeover.resetForTest()
    frame_cache.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_host.resetRealtimeHostForTest()
    realtime_windows.resetRuntimesForTest()
    for name in (
        "NEUROVA_CU_POLICY_JSON",
        "NEUROVA_CU_HIT_TEST",
        "NEUROVA_CU_ACTION_SPEED",
        "NEUROVA_REALTIME_WS_URL",
        "NEUROVA_REALTIME_BASE_URL",
        "NEUROVA_REALTIME_MODEL",
        "NEUROVA_REALTIME_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "neurova.core.app_settings.get_advanced_settings",
        lambda: {"desktop_control_mode": "operate", "desktop_control_mode_channels": {}},
    )
    monkeypatch.setattr(
        "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad"
    )
    yield
    control_mode.resetForTest()
    desktop_pause.resetForTest()
    physical_takeover.resetForTest()
    frame_cache.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_host.resetRealtimeHostForTest()
    realtime_windows.resetRuntimesForTest()


class TestRealtimeGuideMode:
    @pytest.mark.asyncio
    async def testGuideModeRealtimeActionRejectedOverlayAllowed(self):
        from neurova.computer_use import control_mode
        from neurova.computer_use.realtime_session import (
            LocalDuplexProvider,
            RealtimeSession,
        )
        from neurova.computer_use.scoped_state import SessionScope

        control_mode.setMode("t1", "s-guide", "guide")
        provider = LocalDuplexProvider()
        dispatched = []

        async def dispatcher(tool, params):
            dispatched.append((tool, params))
            return {"success": True}

        session = RealtimeSession(
            SessionScope("t1", "s-guide"),
            provider=provider,
            actionDispatcher=dispatcher,
        )
        events = []
        session.bindEventSink(events.append)
        session.start()
        try:
            provider.queueAction("computer_type", {"text": "hi"})
            provider.queueOverlay(
                {"action": "note", "note": {"text": "看这里", "x": 10, "y": 20}}
            )
            out = await session.step()
            assert dispatched == []
            action = out["actions"][0]
            assert action["tool"] == "computer_type"
            assert action["dispatched"] is False
            result = action["result"]
            assert result["success"] is False
            assert result["code"] == "mode_guide_only"
            verdict = result["safety_verdict"]
            assert verdict["allowed"] is False
            assert verdict["code"] == "mode_guide_only"
            assert verdict["gates"]["AS-6"]["ok"] is False
            assert verdict["gates"]["AS-6"]["code"] == "mode_guide_only"

            assert out["overlay"] is not None
            assert out["overlay"]["notes"][0]["text"] == "看这里"
            overlayEvents = [e for e in events if e["kind"] == "overlay"]
            assert overlayEvents
            assert overlayEvents[-1]["payload"]["notes"][0]["text"] == "看这里"
            actionEvents = [
                e for e in events if e["kind"] == "action" and e["payload"].get("tool") == "computer_type"
            ]
            assert actionEvents and actionEvents[-1]["payload"]["dispatched"] is False
            assert actionEvents[-1]["payload"]["code"] == "mode_guide_only"

            annotation = session.safety.evaluatePreAction(
                "computer_point_at",
                {"target_description": "保存"},
                tenantId="t1",
                sessionKey="s-guide",
            )
            assert annotation.allowed is True, annotation.asDict()
        finally:
            session.stop("done")

    @pytest.mark.asyncio
    async def testGuideModeWsOverlayFunctionAllowedActionRejected(self):
        from neurova.computer_use import control_mode
        from neurova.computer_use.realtime_providers import OpenAIRealtimeWSProvider
        from neurova.computer_use.realtime_session import RealtimeSession
        from neurova.computer_use.scoped_state import SessionScope
        from tests.unit.computer_use.test_realtime_provider_ws import (
            _LocalRealtimeServer,
            _waitPump,
        )

        control_mode.setMode("t1", "s-guide-ws", "guide")
        server = _LocalRealtimeServer().start()
        try:
            provider = OpenAIRealtimeWSProvider(
                baseUrl=f"http://127.0.0.1:{server.port}/v1",
                model="gpt-live-1",
                apiKey="sk-test",
            )
            dispatched = []

            async def dispatcher(tool, params):
                dispatched.append((tool, params))
                return {"success": True}

            session = RealtimeSession(
                SessionScope("t1", "s-guide-ws"),
                provider=provider,
                actionDispatcher=dispatcher,
            )
            events = []
            session.bindEventSink(events.append)
            session.start()
            try:
                server.waitFor(lambda ev: ev.get("type") == "session.update")
                server.push({
                    "type": "response.output_item.done",
                    "item": {
                        "type": "function_call",
                        "call_id": "call_overlay",
                        "name": "computer_overlay",
                        "arguments": json.dumps(
                            {"action": "note", "note": {"text": "标注可以", "x": 5, "y": 6}},
                            ensure_ascii=False,
                        ),
                    },
                })
                server.push({
                    "type": "response.output_item.done",
                    "item": {
                        "type": "function_call",
                        "call_id": "call_type",
                        "name": "computer_type",
                        "arguments": json.dumps({"text": "不该执行"}, ensure_ascii=False),
                    },
                })
                result = await _waitPump(
                    session,
                    provider,
                    lambda: session.status()["overlay"]["notes"]
                    and any(
                        e["kind"] == "action"
                        and e["payload"].get("tool") == "computer_type"
                        for e in events
                    ),
                )
                assert dispatched == []
                byTool = {item["tool"]: item for item in result["actions"]}
                assert byTool["computer_overlay"]["dispatched"] is True
                assert byTool["computer_type"]["dispatched"] is False
                assert byTool["computer_type"]["result"]["code"] == "mode_guide_only"
                assert session.status()["overlay"]["notes"][0]["text"] == "标注可以"
                overlayOutput = server.waitFor(
                    lambda ev: ev.get("type") == "conversation.item.create"
                    and (ev.get("item") or {}).get("type") == "function_call_output"
                    and (ev.get("item") or {}).get("call_id") == "call_overlay"
                )[0]
                assert "标注可以" in overlayOutput["item"]["output"]
                typeOutput = server.waitFor(
                    lambda ev: ev.get("type") == "conversation.item.create"
                    and (ev.get("item") or {}).get("type") == "function_call_output"
                    and (ev.get("item") or {}).get("call_id") == "call_type"
                )[0]
                assert "mode_guide_only" in typeOutput["item"]["output"]
            finally:
                session.stop("done")
        finally:
            server.stop()
