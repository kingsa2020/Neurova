# -*- coding: utf-8 -*-
"""实时会话生产装配与生命周期（`realtime_host`）测试。

红灯锚点（实现前应失败）：`neurova.computer_use.realtime_host` 不存在——R0/R1 切片的
`WindowsRealtimeRuntime` 只能由脚本/测试构造，生产上没有任何入口能启动/停止它。
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from PIL import Image


class _Mgr:
    """连续帧源替身：给一张固定画面（跨平台，不依赖真实抓屏）。"""

    def captureScreenImage(self):
        return Image.new("RGB", (96, 60), (30, 40, 50))

    def screen_metadata(self):
        return None


def _lane(available=True, reason="realtime_protocol_ready", voice=True):
    return {
        "available": available,
        "mode": "realtime_stream" if available else "fallback",
        "reason": "realtime_protocol_ready" if available else reason,
        "fallback": "" if available else "fast_slow",
        "model": "rt-model",
        "realtime": available,
        "stream_enabled": available,
        "voice_available": voice,
        "max_fps": 30.0,
        "max_frame_edge": 1280,
    }


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    from neurova.computer_use import desktop_pause, realtime_windows
    from neurova.core import cancel_token

    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_windows.resetRuntimesForTest()
    yield
    from neurova.computer_use import realtime_host

    realtime_host.resetRealtimeHostForTest()
    realtime_windows.resetRuntimesForTest()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()


def _scope(key="s-host"):
    from neurova.computer_use.scoped_state import SessionScope

    return SessionScope("t1", key)


async def _waitUntil(predicate, timeout=3.0, what="条件"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"等待超时：{what}")


class _Forward:
    def __init__(self):
        self.events = []

    def __call__(self, scope, event):
        self.events.append((scope.sessionKey, dict(event)))

    def kinds(self):
        return [event.get("kind") for _, event in self.events]


class TestRealtimeHostStart:
    @pytest.mark.asyncio
    async def testStartRejectsWhenCapabilityUnavailable(self, monkeypatch):
        """能力门不可用（如 NEUROVA_CU_STREAM=off）：如实拒绝，什么都不启动。"""
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use import realtime_windows as rw

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane(False, "stream_disabled"))
        out = rh.startRealtimeForSession(
            _scope(), actionDispatcher=None, manager=_Mgr(),
            provider=rs.LocalDuplexProvider(), enableAudio=False,
        )
        assert out["ok"] is False
        assert out["code"] == "realtime_unavailable"
        assert out["reason"] == "stream_disabled"
        assert rh.getRealtimeEntry(_scope()) is None
        assert rw.getActiveRuntime("t1", "s-host") is None

    @pytest.mark.asyncio
    async def testStartRejectsHonestlyWhenProviderUnsupported(self, monkeypatch):
        """provider 不可创建（WebRTC-only 未实现/未配置）：点名原因，不伪启动。"""
        from neurova.computer_use import realtime_host as rh

        monkeypatch.setattr(rh, "resolveRealtimeProviderConfig", lambda **kw: {
            "found": True, "transport": "webrtc", "protocol": "openai-live",
            "provider": "opencode", "model": "gpt-live-1",
            "live_base_url": "https://example.invalid/v1",
            "api_key": "oc_secret_hidden", "has_api_key": True,
        })
        out = rh.startRealtimeForSession(
            _scope(), actionDispatcher=None, manager=_Mgr(), enableAudio=False,
        )
        assert out["ok"] is False
        assert out["code"] == "realtime_provider_unavailable"
        assert out["reason"] == "webrtc_transport_not_implemented"
        assert "oc_secret_hidden" not in json.dumps(out, ensure_ascii=False)
        assert rh.getRealtimeEntry(_scope()) is None

    @pytest.mark.asyncio
    async def testStartCreatesRuntimePumpTaskAndForwardsUiEvents(self, monkeypatch):
        """正常启动：运行时登记、泵送任务在跑、UI 相关事件转发、逐帧事件不转发。"""
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use import realtime_windows as rw

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        provider = rs.LocalDuplexProvider()
        forward = _Forward()
        scope = _scope()
        out = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(), provider=provider,
            enableAudio=False, enableFrames=True, fps=20.0, maxEdge=64,
            eventForward=forward, owner="alice",
        )
        assert out["ok"] is True and out["already_active"] is False
        assert out["audio_enabled"] is False
        entry = rh.getRealtimeEntry(scope)
        assert entry is not None and entry.runtime.session.state() == "active"
        assert entry.pumpTask is not None and not entry.pumpTask.done()
        assert rw.getActiveRuntime("t1", "s-host") is entry.runtime
        # 连续帧在跑（frame_meta 逐帧事件不得灌给 UI 通道）
        await _waitUntil(
            lambda: entry.runtime.status()["runtime"]["frame_updates"] >= 1, what="首帧",
        )
        provider.queueSpeech("你好，正在处理")
        provider.queueOverlay({"action": "note", "text": "注记一条"})
        await _waitUntil(lambda: "speech" in forward.kinds(), what="speech 事件转发")
        await _waitUntil(lambda: "overlay" in forward.kinds(), what="overlay 事件转发")
        kinds = forward.kinds()
        assert "status" in kinds and "frame_meta" not in kinds
        overlayEvents = [ev for _, ev in forward.events if ev.get("kind") == "overlay"]
        assert overlayEvents[-1]["payload"]["overlay"]["notes"][0]["text"] == "注记一条"
        assert all(key == "s-host" for key, _ in forward.events)

        stopped = rh.stopRealtimeForSession(scope, reason="user_stop")
        assert stopped["stopped"] is True
        assert stopped["status"]["session"]["state"] == "stopped"
        assert rh.getRealtimeEntry(scope) is None
        assert rw.getActiveRuntime("t1", "s-host") is None
        await _waitUntil(lambda: entry.pumpTask.done(), what="泵送任务结束")
        after = entry.runtime.status()
        assert after["frames"]["running"] is False
        assert forward.events[-1][1]["kind"] == "status"
        assert forward.events[-1][1]["payload"]["state"] == "stopped"

    @pytest.mark.asyncio
    async def testSessionEndByItselfStopsPumpAndReclaimsCapture(self, monkeypatch):
        """会话自行终止（provider 断线/失败）：泵送退出、采集回收、宿主条目清掉。"""
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use import realtime_windows as rw

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        scope = _scope("s-selfend")
        out = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(),
            provider=rs.LocalDuplexProvider(), enableAudio=False,
            enableFrames=True, fps=20.0, maxEdge=64,
        )
        assert out["ok"] is True
        entry = rh.getRealtimeEntry(scope)
        await _waitUntil(
            lambda: entry.runtime.status()["runtime"]["frame_updates"] >= 1, what="首帧",
        )
        entry.runtime.session.stop("provider_disconnected:connection_lost")
        await _waitUntil(lambda: entry.pumpTask.done(), what="泵送任务随会话终止退出")
        await _waitUntil(lambda: rh.getRealtimeEntry(scope) is None, what="宿主条目清除")
        assert rw.getActiveRuntime("t1", "s-selfend") is None
        after = entry.runtime.status()
        assert after["frames"]["running"] is False
        assert after["session"]["reason"] == "provider_disconnected:connection_lost"

    @pytest.mark.asyncio
    async def testStartIsIdempotentWhileActive(self, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        scope = _scope("s-idem")
        providerA = rs.LocalDuplexProvider()
        providerB = rs.LocalDuplexProvider()
        first = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(),
            provider=providerA, enableAudio=False, enableFrames=False,
        )
        second = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(),
            provider=providerB, enableAudio=False, enableFrames=False,
        )
        assert first["ok"] is True and second["ok"] is True
        assert second["already_active"] is True
        # 已激活时不换 provider、不重启，只回现有状态
        assert rh.getRealtimeEntry(scope).runtime.session.provider is providerA
        rh.stopRealtimeForSession(scope)

    @pytest.mark.asyncio
    async def testAudioFollowsVoiceSwitch(self, monkeypatch):
        """请求要音频但语音开关关闭：不开麦克风，响应里如实回报 audio_enabled=False。"""
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane(voice=False))
        scope = _scope("s-voice")
        out = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(),
            provider=rs.LocalDuplexProvider(), enableAudio=True, enableFrames=False,
        )
        assert out["ok"] is True and out["audio_enabled"] is False
        assert rh.getRealtimeEntry(scope).runtime.audio is None
        rh.stopRealtimeForSession(scope)

    @pytest.mark.asyncio
    async def testOverlayForwardingCarriesCanonicalStateAndEmptyClear(self, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        provider = rs.LocalDuplexProvider()
        forward = _Forward()
        scope = _scope("s-overlay-contract")
        out = rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(), provider=provider,
            enableAudio=False, enableFrames=False, eventForward=forward,
        )
        assert out["ok"] is True
        provider.queueOverlay({"action": "mark", "shape": "point", "coords": {"x": 1, "y": 2}, "label": "点"})
        provider.queueOverlay({"action": "note", "note": {"text": "看这里", "x": 3, "y": 4}})
        provider.queueOverlay({"action": "clear", "scope": "all"})
        provider.queueOverlay({"action": "clear_all"})
        await _waitUntil(
            lambda: len([1 for _, ev in forward.events if ev.get("kind") == "overlay"]) >= 4,
            what="4 条 overlay 事件转发",
        )
        overlays = [ev["payload"] for _, ev in forward.events if ev.get("kind") == "overlay"]
        states = [payload.get("overlay") for payload in overlays]
        assert all(isinstance(state, dict) for state in states)
        assert all(set(state) == {"marks", "notes", "summary", "revision", "coordinate_space"} for state in states)
        assert [state["revision"] for state in states] == [1, 2, 3, 4]
        assert states[0]["marks"][0]["shape"] == "point"
        assert states[1]["notes"][0]["text"] == "看这里"
        assert states[2]["marks"] == [] and states[2]["notes"] == [] and states[2]["summary"] == ""
        assert states[3]["marks"] == [] and states[3]["notes"] == [] and states[3]["revision"] == 4
        for payload in overlays:
            assert set(payload) == {"overlay"}
        dumped = json.dumps(states, ensure_ascii=False)
        assert "base64" not in dumped and "png" not in dumped.lower()
        rh.stopRealtimeForSession(scope)

    def testStartRequiresRunningLoop(self, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        with pytest.raises(RuntimeError):
            rh.startRealtimeForSession(
                _scope(), actionDispatcher=None, manager=_Mgr(),
                provider=rs.LocalDuplexProvider(), enableAudio=False, enableFrames=False,
            )


class TestRealtimeHostCommands:
    @pytest.mark.asyncio
    async def testSubmitTextAndApproveReviewRouteToSession(self, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        scope = _scope("s-cmd")
        assert rh.submitRealtimeText(scope, "你好")["ok"] is False
        assert rh.submitRealtimeText(scope, "你好")["reason"] == "realtime_not_active"
        assert rh.approveRealtimeReview(scope, "r0", approver="alice")["approved"] is False
        rh.startRealtimeForSession(
            scope, actionDispatcher=None, manager=_Mgr(),
            provider=rs.LocalDuplexProvider(), enableAudio=False, enableFrames=False,
        )
        assert rh.submitRealtimeText(scope, "   ")["reason"] == "empty_text"
        sent = rh.submitRealtimeText(scope, "输入 hello")
        assert sent["ok"] is True
        assert rh.getRealtimeEntry(scope).runtime.session.status()["counters"]["texts_received"] == 1
        verdict = rh.getRealtimeEntry(scope).runtime.session.safety.evaluatePreAction(
            "computer_type", {"text": "请发送这封邮件，然后永久删除附件"},
            tenantId="t1", sessionKey="s-cmd",
        )
        assert verdict.review_required is True
        approved = rh.approveRealtimeReview(scope, verdict.review_id, approver="alice")
        assert approved["approved"] is True and approved["approver"] == "alice"
        rh.stopRealtimeForSession(scope)
