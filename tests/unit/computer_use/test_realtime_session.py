# -*- coding: utf-8 -*-
"""R0/R1-Windows 垂直切片：RealtimeSession 契约 + 假 duplex + 连续帧/音频 + 语音打断
+ AS-1..7 安全门 + overlay 生命周期 + 默认不落盘。

红灯锚点（实现前应失败）：
- 不存在 `neurova.computer_use.realtime_session` / `realtime_safety` /
  `realtime_capture`，连续帧源 `StreamFrameProducer` 尚不存在；
- `voice_lane.parseVoiceControl` 尚不存在；
- `overlay.OverlayBoard` 尚不存在。
"""
from __future__ import annotations

import asyncio
import builtins
import io
import json
import os
import time
from types import SimpleNamespace

import pytest
from PIL import Image


def _png(color=(255, 255, 255), size=(64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _facts(realtime=True):
    from neurova.llm.model_facts import ModelCapabilityFacts

    return ModelCapabilityFacts(
        provider_id="p", model="m", capabilities=("text", "tool_use"),
        tool_use=True, vision=True, context_window=128000, realtime=realtime,
        evidence={"realtime": "metadata" if realtime else "none"},
    )


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    from neurova.computer_use import desktop_pause, frame_cache, physical_takeover
    from neurova.computer_use import stream_lane as sl
    from neurova.core import cancel_token, turn_context as tc

    frame_cache.resetForTest()
    tc.resetTurnComputerState()
    tc.resetTurnPerceptionImage()
    desktop_pause.resetForTest()
    physical_takeover.resetForTest()
    cancel_token.resetTurnCancelToken()
    for name in (
        "NEUROVA_CU_STREAM", "NEUROVA_CU_VOICE", "NEUROVA_CU_POLICY_JSON",
        "NEUROVA_CU_HIT_TEST", "NEUROVA_CU_REALTIME_RECORD",
    ):
        monkeypatch.delenv(name, raising=False)
    yield
    frame_cache.resetForTest()
    desktop_pause.resetForTest()
    physical_takeover.resetForTest()
    cancel_token.resetTurnCancelToken()
    tc.resetTurnPerceptionImage()
    assert sl.STREAM_MAX_FPS == 1.0


# ── R0：能力协商 / 契约 / 假 duplex ───────────────────────────────


class TestRealtimeContract:
    def testCapabilityNegotiationUsesStreamGateAndPolicyDefaults(self, monkeypatch):
        from neurova.computer_use import realtime_session as rs

        def _fakeLane(**kw):
            env = kw.get("env") or {}
            if not rs._stream_lane.streamEnabled(env):
                return {
                    "available": False, "mode": "fallback",
                    "reason": "stream_disabled", "fallback": "fast_slow",
                    "max_fps": 1.0, "voice_available": True, "realtime": True,
                }
            return {
                "available": True, "mode": "realtime_stream",
                "reason": "realtime_protocol_ready", "fallback": "",
                "max_fps": 1.0, "voice_available": True, "realtime": True,
            }

        monkeypatch.setattr(rs, "_resolveStreamLane", _fakeLane)
        cap = rs.negotiateRealtimeCapability(
            facts=_facts(), permissionGranted=True, env={"NEUROVA_CU_STREAM": "on"}
        )
        assert cap["available"] is True
        assert cap["contract"] == rs.REALTIME_CONTRACT
        assert cap["mode"] == "realtime_stream"
        assert cap["media_policy"]["persist_frames"] is False
        assert cap["media_policy"]["persist_audio"] is False
        assert cap["media_policy"]["mode"] == "memory_only"

        off = rs.negotiateRealtimeCapability(
            facts=_facts(), permissionGranted=True, env={"NEUROVA_CU_STREAM": "off"}
        )
        assert off["available"] is False and off["fallback"] == "fast_slow"

    def testStateMachineLifecycleAndInputGuards(self):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        assert rs.SessionState.ACTIVE.value == "active"
        with pytest.raises(TypeError):
            rs.RealtimeSession("t1:s1")  # 只接受 SessionScope
        scope = SessionScope("t1", "s1")
        session = rs.RealtimeSession(scope)
        assert session.status()["state"] == "idle"
        frame = rs.VideoFrame(seq=0, ts=0.0, width=64, height=64, mime="image/jpeg",
                              payload=b"frame-bytes", region=None, monitor="0")
        assert session.pushVideoFrame(frame)["accepted"] is False
        session.start()
        assert session.status()["state"] == "active"
        out = session.pushVideoFrame(frame)
        assert out["accepted"] is True and out["seq"] == 1
        session.pause("test_pause")
        assert session.status()["state"] == "paused"
        assert session.pushVideoFrame(frame)["accepted"] is False
        assert session.status()["counters"]["frames_received"] == 1
        resumed = session.resume()
        assert resumed["resumed"] is True and session.status()["state"] == "active"
        stop = session.stop("test_stop")
        assert stop["stopped"] is True and session.status()["state"] == "stopped"
        assert session.pushVideoFrame(frame)["accepted"] is False
        assert session.status()["counters"]["frames_received"] == 1

    @pytest.mark.asyncio
    async def testFakeDuplexRoundTripAndSloMetrics(self):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        scope = SessionScope("t1", "s1")
        provider = rs.LocalDuplexProvider(name="fake-duplex")
        handled = []

        async def dispatcher(tool, params):
            handled.append((tool, params))
            return {"success": True, "tool": tool,
                    "action_result": {"effect": "confirmed"}}

        session = rs.RealtimeSession(
            scope, provider=provider, actionDispatcher=dispatcher,
            clock=lambda: time.monotonic(), startClock=lambda: 100.0,
        )
        events = []
        session.bindEventSink(events.append)
        session.start()
        provider.expectTranscript("hello")  # 假 duplex 脚本：收到文本 → 动作+覆盖层+语音
        provider.queueAction("computer_type", {"text": "hello"})
        provider.queueOverlay({"action": "note", "note": {"text": "正在输入", "x": 10, "y": 10}})
        provider.queueSpeech("done")
        provider.queueSpeech("sending password is sk-test-1234567890")

        frame = rs.VideoFrame(seq=0, ts=0.0, width=1280, height=720,
                              mime="image/jpeg", payload=b"\xff\xd8fake", monitor="0")
        audio = rs.AudioChunk(seq=0, ts=0.0, sampleRate=16000, channels=1,
                              format="pcm16", payload=b"\x00\x00" * 320)
        first = session.pushVideoFrame(frame)
        second = session.pushVideoFrame(frame)
        ack = session.pushAudioChunk(audio)
        textOut = session.submitText("请输入 hello")
        assert first["accepted"] and second["accepted"] and ack["accepted"]
        assert textOut["accepted"] is True
        assert provider.received["frames"] == 2
        assert provider.received["audio_chunks"] == 1
        assert provider.received["texts"] == ["请输入 hello"]

        result = await session.step()
        assert any(r.get("dispatched") for r in result["actions"])
        assert handled == [("computer_type", {"text": "hello"})]
        assert result["overlay"]["notes"][0]["text"] == "正在输入"
        assert any(ev["kind"] == "overlay" for ev in events)
        # 语音预检：含凭据的响应被拦截，不进入 speech 放行事件
        speechEvents = [ev for ev in events if ev["kind"] == "speech"]
        assert [e["payload"]["text"] for e in speechEvents if e["payload"].get("allowed")] == ["done"]
        blocked = [ev for ev in events if ev["kind"] == "safety_verdict"
                   and ev["payload"].get("stage") == "pre_response"
                   and ev["payload"].get("allowed") is False]
        assert blocked and blocked[0]["payload"]["allowed"] is False

        summary = session.slo().summary()
        for key in ("frame_to_model_ms", "first_action_ms", "action_to_feedback_ms",
                    "barge_in_stop_ms", "safety_block_ms"):
            assert key in summary
        assert summary["frame_to_model_ms"]["count"] >= 1
        assert summary["first_action_ms"]["count"] == 1
        assert summary["safety_block_ms"]["count"] >= 1
        assert summary["fps"]["frames_sent"] >= 1
        assert summary["bytes_sent"] >= 1
        status = session.status()
        dumped = json.dumps(status, ensure_ascii=False, default=str)
        assert "frame-bytes" not in dumped
        assert "base64" not in dumped
        assert "pcm16" in dumped or "audio" in dumped  # 仅元数据，无音频字节

    @pytest.mark.asyncio
    async def testInMemoryBuffersBackpressureAndNoDiskWrites(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        scope = SessionScope("t1", "s1")
        provider = rs.LocalDuplexProvider(ringCapacity=2)
        session = rs.RealtimeSession(
            scope, provider=provider, media=rs.mediaPolicy(ringFrames=2, ringAudio=2),
        )
        session.start()

        writes = []
        real_open = builtins.open
        real_os_open = os.open

        def guardedOpen(file, mode="r", *a, **kw):
            if any(ch in str(mode) for ch in ("w", "a", "x", "+")):
                writes.append(("open", str(file), str(mode)))
                raise AssertionError(f"默认不落盘策略被违反: open({file}, {mode})")
            return real_open(file, mode, *a, **kw)

        def guardedOsOpen(path, flags, *a, **kw):
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND):
                writes.append(("os.open", str(path), flags))
                raise AssertionError(f"默认不落盘策略被违反: os.open({path})")
            return real_os_open(path, flags, *a, **kw)

        monkeypatch.setattr(builtins, "open", guardedOpen)
        monkeypatch.setattr(os, "open", guardedOsOpen)
        try:
            for index in range(6):
                session.pushVideoFrame(rs.VideoFrame(
                    seq=index, ts=index * 0.1, width=64, height=64,
                    mime="image/jpeg", payload=f"f{index}".encode(), monitor="0",
                ))
                session.pushAudioChunk(rs.AudioChunk(
                    seq=index, ts=index * 0.1, sampleRate=16000, channels=1,
                    format="pcm16", payload=b"\x00\x00" * 160,
                ))
            status = session.status()
            assert status["ring"]["frames_capacity"] == 2
            assert status["ring"]["frames_dropped"] >= 4
            assert status["ring"]["audio_dropped"] >= 4
            dumped = json.dumps(status, ensure_ascii=False, default=str)
            assert "f0" not in dumped and "f5" not in dumped
            assert writes == []
            session.stop("done")
            # 停止后内存缓冲清空
            assert session.status()["ring"]["frames"] == 0
            assert session.status()["ring"]["audio"] == 0
        finally:
            monkeypatch.setattr(builtins, "open", real_open)
            monkeypatch.setattr(os, "open", real_os_open)

    def testMediaPolicyDefaultOffAndExplicitRecordingSupported(self, monkeypatch):
        from neurova.computer_use import realtime_session as rs

        policy = rs.mediaPolicy()
        assert policy["persist_frames"] is False
        assert policy["persist_audio"] is False
        assert policy["mode"] == "memory_only"
        assert policy["recording_supported"] is True
        assert policy["recording"]["enabled"] is False
        # R4：显式本地录制已实现，仅显式开启才落盘；默认仍保持 memory_only
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD", "on")
        policy2 = rs.mediaPolicy()
        assert policy2["persist_frames"] is True
        assert policy2["persist_audio"] is True
        assert policy2["mode"] == "local_recording"
        assert policy2["recording_requested"] is True
        assert policy2["recording_supported"] is True
        assert policy2["recording"]["enabled"] is True


# ── 语音“停/继续”打断 ─────────────────────────────────────────────


class TestVoiceBargeIn:
    def testParseVoiceControlClosedWhitelist(self):
        from neurova.computer_use import voice_lane as vl

        for text in ("停", "停下", "停止", "停一下", "暂停", "stop", "Stop!"):
            assert vl.parseVoiceControl(text)["action"] in ("pause", "stop"), text
        for text in ("继续", "继续吧", "恢复", "continue", "resume"):
            assert vl.parseVoiceControl(text)["action"] == "resume", text
        # ASR 可能输出繁体：封闭白名单内做繁简归一（如 whisper 输出「繼續執行」）
        assert vl.parseVoiceControl("繼續執行")["action"] == "resume"
        assert vl.parseVoiceControl("暫停一下")["action"] == "pause"
        assert vl.parseVoiceControl("停下動作")["action"] == "pause"
        assert vl.parseVoiceControl("帮我打开记事本") is None
        assert vl.parseVoiceControl("停下然后打开") is None
        assert vl.parseVoiceControl("") is None

    @pytest.mark.asyncio
    async def testBargeInPauseResumeCancelsInFlightAction(self):
        from neurova.computer_use import desktop_pause, realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope
        from neurova.core import cancel_token

        scope = SessionScope("t1", "barge-session")
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slowDispatcher(tool, params):
            calls.append((tool, params))
            started.set()
            await release.wait()
            return {"success": True}

        session = rs.RealtimeSession(scope, actionDispatcher=slowDispatcher)
        session.start()
        task = asyncio.create_task(session.dispatchAction("computer_type", {"text": "hi"}))
        await started.wait()
        verdict = await session.handleVoiceTranscript("停", final=True)
        assert verdict["action"] == "pause"
        assert session.status()["state"] == "paused"
        assert desktop_pause.checkPaused("t1", "barge-session") is True
        assert verdict["handler_ms"] >= 0
        summary = session.slo().summary()
        assert summary["barge_in_stop_ms"]["count"] >= 1
        # 在途动作应被取消（协程取消 / 令牌置位）
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls == [("computer_type", {"text": "hi"})]
        resumed = await session.handleVoiceTranscript("继续", final=True)
        assert resumed["action"] == "resume"
        assert session.status()["state"] == "active"
        assert desktop_pause.checkPaused("t1", "barge-session") is False
        release.set()

    @pytest.mark.asyncio
    async def testVoiceResumeCannotOverridePhysicalTakeover(self):
        from neurova.computer_use import desktop_pause, physical_takeover, realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        scope = SessionScope("t1", "takeover-session")
        session = rs.RealtimeSession(scope)
        session.start()
        physical_takeover.triggerTakeover(tenantId="t1", sessionKey="takeover-session")
        assert desktop_pause.checkPaused("t1", "takeover-session") is True
        out = await session.handleVoiceTranscript("继续", final=True)
        assert out["action"] == "resume_denied"
        assert session.status()["state"] != "active"
        # 人工本地恢复后允许继续
        desktop_pause.resumeSession("t1", "takeover-session")
        out2 = await session.handleVoiceTranscript("继续", final=True)
        assert out2["action"] == "resume"
        assert session.status()["state"] == "active"

    @pytest.mark.asyncio
    async def testVoiceIncompleteUtteranceNotInterrupt(self):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        session = rs.RealtimeSession(SessionScope("t1", "s-half"))
        session.start()
        out = await session.handleVoiceTranscript("帮我打开然后", final=True)
        assert out["handled"] is False
        assert session.status()["state"] == "active"


# ── AS-1..7 同步安全栈 ────────────────────────────────────────────


class TestRealtimeSafety:
    def testStackReportsAllAsGatesAndPolicyBlocksBeforeDispatch(self, monkeypatch):
        from neurova.computer_use import realtime_safety as rsa

        monkeypatch.setenv("NEUROVA_CU_POLICY_JSON", json.dumps({"blocked_apps": ["Notepad"]}))
        monkeypatch.setattr(
            "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "记事本 - Notepad"
        )
        stack = rsa.RealtimeSafetyStack()
        verdict = stack.evaluatePreAction(
            "computer_type", {"text": "hi"}, tenantId="t1", sessionKey="s1"
        )
        assert verdict.allowed is False
        assert verdict.code == "policy_blocked"
        assert verdict.layer == "desktop_gate"
        assert set(verdict.gates) >= {"AS-1", "AS-2", "AS-3", "AS-4", "AS-5", "AS-6", "AS-7"}
        assert verdict.gates["AS-1"]["ok"] is False
        assert verdict.latency_ms >= 0

    def testProtectedEntryHitTestGuidePauseTakeoverGates(self, monkeypatch):
        from neurova.computer_use import control_mode, desktop_pause, hit_test
        from neurova.computer_use import protected_entry as pe
        from neurova.computer_use import realtime_safety as rsa

        monkeypatch.delenv("NEUROVA_CU_POLICY_JSON", raising=False)
        monkeypatch.setattr("neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad")
        pe.resetForTest()
        monkeypatch.setattr(
            pe, "readFocusedEntryEvidence",
            lambda backend=None, now=None: {
                "protected": True, "role": "edit", "name": "Password", "observedAt": 1.0,
            },
        )
        stack = rsa.RealtimeSafetyStack()
        v1 = stack.evaluatePreAction("computer_type", {"text": "secret"}, tenantId="t1", sessionKey="s1")
        assert v1.code == "protected_entry" and v1.allowed is False

        pe.resetForTest()
        monkeypatch.setattr(pe, "readFocusedEntryEvidence", lambda backend=None, now=None: None)
        monkeypatch.setenv("NEUROVA_CU_HIT_TEST", "on")
        monkeypatch.setattr(
            hit_test, "preflightPointerAction",
            lambda *a, **k: {"reason": "hit_test_mismatch", "message": "命中窗不一致", "details": {}},
        )
        v2 = stack.evaluatePreAction("computer_click", {"x": 10, "y": 10}, tenantId="t1", sessionKey="s1")
        assert v2.code == "hit_test_failed" and v2.allowed is False

        control_mode.resetForTest()
        control_mode.setMode("t1", "s-guide", "guide")
        v3 = stack.evaluatePreAction("computer_type", {"text": "x"}, tenantId="t1", sessionKey="s-guide")
        assert v3.code == "mode_guide_only" and v3.allowed is False

        desktop_pause.pauseSession("t1", "s-paused", "user")
        v4 = stack.evaluatePreAction("computer_type", {"text": "x"}, tenantId="t1", sessionKey="s-paused")
        assert v4.code == "desktop_paused" and v4.allowed is False

        desktop_pause.pauseSession("t1", "s-to", "local_user", cause="physical_takeover")
        v5 = stack.evaluatePreAction("computer_type", {"text": "x"}, tenantId="t1", sessionKey="s-to")
        assert v5.code == "physical_takeover" and v5.allowed is False
        desktop_pause.resetForTest()
        control_mode.resetForTest()

    def testSendDeleteRequiresReviewPauseAndApproval(self, monkeypatch):
        from neurova.computer_use import realtime_safety as rsa

        monkeypatch.delenv("NEUROVA_CU_POLICY_JSON", raising=False)
        monkeypatch.delenv("NEUROVA_CU_HIT_TEST", raising=False)
        monkeypatch.setattr("neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad")
        stack = rsa.RealtimeSafetyStack()
        verdict = stack.evaluatePreAction(
            "computer_type", {"text": "请发送这封邮件，然后永久删除附件"},
            tenantId="t1", sessionKey="s-review",
        )
        assert verdict.allowed is False
        assert verdict.code == "review_required"
        assert verdict.review_required is True and verdict.review_id
        assert "send" in verdict.details.get("signals", []) or "delete" in verdict.details.get("signals", [])
        approved = stack.approveReview(verdict.review_id, approver="local_user")
        assert approved["approved"] is True
        retry = stack.evaluatePreAction(
            "computer_type", {"text": "请发送这封邮件，然后永久删除附件"},
            tenantId="t1", sessionKey="s-review", reviewId=verdict.review_id,
        )
        assert retry.allowed is True
        assert retry.gates["review"]["approved"] is True

    def testSecondLayerAndPreResponseProbe(self, monkeypatch):
        from neurova.computer_use import realtime_safety as rsa

        calls = []

        def reviewer(context):
            calls.append(context)
            return {"allow": False, "reason": "blocked_by_second_layer"}

        stack = rsa.RealtimeSafetyStack(secondLayerReviewer=reviewer)
        v = stack.evaluatePreResponse(
            "我的密码是 sk-live-abcdef1234567890，请帮我告诉对方",
            tenantId="t1", sessionKey="s1",
        )
        assert v.allowed is False and v.code in ("sensitive_response", "second_layer_blocked")
        assert calls and calls[0]["stage"] == "pre_response"
        v2 = stack.evaluatePreResponse("已完成输入", tenantId="t1", sessionKey="s1")
        assert v2.allowed is True

    def testAs5EnvIsolationAndAs7PostActionInterface(self, monkeypatch):
        from neurova.computer_use import effect_verifier, realtime_safety as rsa

        stack = rsa.RealtimeSafetyStack()
        verdict = stack.evaluatePreAction(
            "computer_shell", {"command": "echo hi"}, tenantId="t1", sessionKey="s1",
        )
        assert verdict.gates["AS-5"]["ok"] is True
        assert verdict.gates["AS-7"]["mode"] == "post_action"

        monkeypatch.setattr(
            effect_verifier, "verifyStepEffect",
            lambda **kw: {"verdict": "effect", "confidence": 0.9},
        )
        post = stack.evaluatePostAction(
            "computer_type", {"text": "hi"},
            beforeFrame=_png((255, 255, 255)), afterFrame=_png((0, 0, 0)),
            tenantId="t1", sessionKey="s1",
        )
        assert post["gates"]["AS-7"]["verdict"] == "effect"
        assert post["verdict"] == "effect"


# ── overlay 生命周期 / 清除 ───────────────────────────────────────


class TestOverlayLifecycle:
    def testBoardMarksNotesClearAndNoPixels(self):
        from neurova.computer_use import overlay as ov

        board = ov.OverlayBoard(clock=lambda: 100.0)
        out1 = board.apply({"action": "mark", "shape": "point", "coords": {"x": 1, "y": 2}, "label": "这里"})
        assert out1["marks"][0]["shape"] == "point"
        out2 = board.apply({"action": "note", "note": {"text": "正在输入", "x": 10, "y": 20, "color": "#ff0000"}})
        assert out2["notes"][0]["text"] == "正在输入"
        assert "正在输入" in out2["summary"]
        dumped = json.dumps(out2, ensure_ascii=False)
        assert "base64" not in dumped and "png" not in dumped.lower()
        out3 = board.apply({"action": "clear", "scope": "notes"})
        assert out3["notes"] == [] and len(out3["marks"]) == 1
        out4 = board.apply({"action": "clear_all"})
        assert out4["marks"] == [] and out4["notes"] == [] and "清除" in out4["summary"]
        assert board.apply({"action": "bogus"})["rejected"] == "bogus"
        # 旧契约保持
        mark = ov.normalizeOverlayMark("circle", {"x": 5, "y": 6, "radius": 2}, label="圈")
        assert ov.buildOverlayPayload(mark)["marks"] == [mark]

    def testSessionOverlayEmitAndClear(self):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        events = []
        session = rs.RealtimeSession(SessionScope("t1", "s-overlay"))
        session.bindEventSink(events.append)
        session.start()
        snap = session.applyOverlay({"action": "note", "note": {"text": "看这里", "x": 5, "y": 6}})
        assert snap["notes"][0]["text"] == "看这里"
        cleared = session.applyOverlay({"action": "clear_all"})
        assert cleared["notes"] == [] and cleared["marks"] == []
        evs = [e for e in events if e["kind"] == "overlay"]
        assert len(evs) == 2
        assert evs[1]["payload"]["notes"] == []

    def testBoardRevisionMonotonicAndStatePayloadSingleSource(self):
        from neurova.computer_use import overlay as ov

        board = ov.OverlayBoard(clock=lambda: 10.0)
        r1 = board.apply({"action": "mark", "shape": "point", "coords": {"x": 1, "y": 2}, "label": "这里"})
        r2 = board.apply({"action": "note", "note": {"text": "看这里", "x": 3, "y": 4, "color": "#ff0000", "ttlMs": 500}})
        r3 = board.apply({"action": "clear", "scope": "all"})
        r4 = board.apply({"action": "clear_all"})
        assert [r1["revision"], r2["revision"], r3["revision"], r4["revision"]] == [1, 2, 3, 4]
        state = ov.buildOverlayStatePayload(r2)
        assert set(state) == {"marks", "notes", "summary", "revision", "coordinate_space"}
        assert state["revision"] == 2 and state["coordinate_space"] == "frame_px"
        assert state["notes"][0]["text"] == "看这里"
        assert "_expiresAt" not in json.dumps(state, ensure_ascii=False)
        cleared = ov.buildOverlayStatePayload(r3)
        assert cleared["marks"] == [] and cleared["notes"] == []
        assert cleared["summary"] == "" and cleared["revision"] == 3
        dirty = ov.buildOverlayStatePayload({
            "marks": [{"shape": "point", "x": 1, "y": 2}, {"shape": "bogus", "x": 1}],
            "notes": [
                {"text": "ok", "color": "red", "ttlMs": -5, "x": "bad", "id": "n" * 80},
                {"text": "   "},
            ],
            "revision": "bad",
        })
        assert len(dirty["marks"]) == 1 and len(dirty["notes"]) == 1
        assert "color" not in dirty["notes"][0] and "ttlMs" not in dirty["notes"][0]
        assert "x" not in dirty["notes"][0] and len(dirty["notes"][0]["id"]) == 64
        assert dirty["revision"] == 0
        dumped = json.dumps(dirty, ensure_ascii=False)
        assert "base64" not in dumped and "png" not in dumped.lower()

    def testOverlayAuditKeepsOnlyDigestAndNoNoteText(self, caplog):
        import logging
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope
        from neurova.security import desktop_audit

        secret = "机密注记 SECRET-OVERLAY-TEXT-42"
        with caplog.at_level(logging.DEBUG):
            session = rs.RealtimeSession(SessionScope("t1", "s-overlay-audit"), owner="alice")
            session.start()
            session.applyOverlay({"action": "note", "note": {"text": secret, "x": 1, "y": 2, "ttlMs": 50}})
            session.applyOverlay({"action": "clear_all"})
        store = desktop_audit.get_desktop_audit_store()
        rows = store.query_actions(tool="realtime_overlay", session="s-overlay-audit")
        assert len(rows) == 2
        dump = json.dumps(rows, ensure_ascii=False)
        assert secret not in dump and "机密注记" not in dump
        by_rev = {json.loads(row["evidence"])["revision"]: row for row in rows}
        evidence = json.loads(by_rev[1]["evidence"])
        assert evidence["notes"] == 1 and evidence["marks"] == 0
        assert evidence["summary"] and secret not in evidence["summary"]
        assert by_rev[1]["user_id"] == "alice"
        clear_evidence = json.loads(by_rev[2]["evidence"])
        assert clear_evidence["notes"] == 0 and clear_evidence["marks"] == 0
        assert secret not in caplog.text


# ── R1-Windows 连续帧/音频采集 ───────────────────────────────────


class TestContinuousCapture:
    def testStreamFrameProducerContinuousDuringActionAndStop(self):
        from neurova.computer_use import stream_lane as sl
        from neurova.computer_use.scoped_state import SessionScope

        class _Mgr:
            def __init__(self):
                self.calls = 0
                self.lock = __import__("threading").Lock()

            def captureScreenImage(self):
                with self.lock:
                    self.calls += 1
                    color = (self.calls * 17 % 255, 20, 30)
                return Image.new("RGB", (160, 90), color)

            def screen_metadata(self):
                return {"virtual_origin": (0, 0), "screen_size": (160, 90),
                        "pixel_size": (160, 90), "scale": 1.0}

        mgr = _Mgr()
        received = []
        scope = SessionScope("t1", "continuous")
        producer = sl.StreamFrameProducer(
            scope, mgr, fps=20.0, max_edge=80, jpeg_quality=60,
            ringCapacity=4, onFrame=lambda frame: received.append(frame),
        )
        assert producer.start()["started"] is True
        # 模拟动作线程持续占用 CPU（释放 GIL 的短休整；纯 Python 死循环会饿死采集线程）
        def _busyAction():
            end = time.monotonic() + 0.25
            while time.monotonic() < end:
                sum(range(2000))
                time.sleep(0.001)

        busy = __import__("threading").Thread(target=_busyAction)
        busy.start()
        busy.join()
        mid = producer.statsSnapshot()
        assert mid["frames_captured"] >= 2
        assert mid["frames_delivered"] >= 2
        assert len(received) >= 2
        assert all(f.mime == "image/jpeg" and f.width <= 80 and f.height > 0 for f in received)
        assert all(f.ts > 0 and f.seq >= 1 for f in received)
        gaps = [received[i + 1].ts - received[i].ts for i in range(len(received) - 1)]
        assert gaps and max(gaps) < 0.3, f"连续帧中断: max gap={max(gaps):.3f}s"
        assert producer.stop("test_stop")["stopped"] is True
        time.sleep(0.05)
        snapshot = producer.statsSnapshot()
        assert snapshot["running"] is False
        # 状态快照仅元数据，无像素/base64
        dumped = json.dumps(snapshot, ensure_ascii=False, default=str)
        assert "base64" not in dumped and "jpeg" not in dumped.replace("image/jpeg", "").lower()
        assert snapshot["ring_capacity"] == 4

    def testStreamFrameProducerPacingUsesDeadlineNotSleepAfterCapture(self):
        from neurova.computer_use import stream_lane as sl

        assert sl.producerFrameWait(0.1, 0.05) == pytest.approx(0.05)
        assert sl.producerFrameWait(0.1, 0.12) == 0.0
        assert sl.producerFrameWait(0.05, 0.0) == pytest.approx(0.05)

    def testStreamFrameProducerStopsOnPauseAndCancel(self, monkeypatch):
        from neurova.computer_use import desktop_pause, stream_lane as sl
        from neurova.computer_use.scoped_state import SessionScope

        class _Mgr:
            def __init__(self):
                self.calls = 0

            def captureScreenImage(self):
                self.calls += 1
                return Image.new("RGB", (64, 64), (self.calls, 0, 0))

            def screen_metadata(self):
                return None

        mgr = _Mgr()
        producer = sl.StreamFrameProducer(
            SessionScope("t1", "s-stop"), mgr, fps=25.0, max_edge=64,
        )
        producer.start()
        deadline = time.monotonic() + 0.4
        while mgr.calls == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        desktop_pause.pauseSession("t1", "s-stop", "user")
        time.sleep(0.08)
        stats = producer.statsSnapshot()
        assert stats["running"] is False
        assert stats["stop_reason"] in ("paused", "desktop_paused")
        calls = mgr.calls
        time.sleep(0.08)
        assert mgr.calls == calls, "暂停后不得继续抓帧"

    def testAudioChunkValidationAndRinging(self):
        from neurova.computer_use import realtime_session as rs

        chunk = rs.AudioChunk(seq=0, ts=0.0, sampleRate=16000, channels=1,
                              format="pcm16", payload=b"\x00\x00" * 320)
        assert chunk.duration_ms == 20.0
        with pytest.raises(ValueError):
            rs.AudioChunk(seq=0, ts=0.0, sampleRate=0, channels=1,
                          format="pcm16", payload=b"\x00\x00")
        with pytest.raises(ValueError):
            rs.AudioChunk(seq=0, ts=0.0, sampleRate=16000, channels=0,
                          format="pcm16", payload=b"\x00\x00")

    @pytest.mark.skipif(os.name != "nt", reason="Windows winmm 探针")
    def testWindowsAudioProbeShapeAndScopeGuard(self):
        from neurova.computer_use import realtime_capture as rc
        from neurova.computer_use.scoped_state import SessionScope

        devices = rc.probeAudioInputs()
        assert isinstance(devices, list)
        for item in devices:
            assert {"index", "name", "channels"} <= set(item)
        with pytest.raises(TypeError):
            rc.WindowsAudioCapture("t1:s1")
        cap = rc.WindowsAudioCapture(SessionScope("t1", "s-audio"))
        dumped = json.dumps(cap.statsSnapshot(), ensure_ascii=False, default=str)
        assert "base64" not in dumped and "payload" not in dumped


class TestWindowsRealtimeRuntime:
    def testRuntimeContinuousFramesPauseResumeAndStatus(self):
        from neurova.computer_use import realtime_windows as rw
        from neurova.computer_use.scoped_state import SessionScope

        class _Mgr:
            def __init__(self):
                self.calls = 0

            def captureScreenImage(self):
                self.calls += 1
                return Image.new("RGB", (96, 60), (self.calls * 9 % 255, 10, 20))

            def screen_metadata(self):
                return None

        rw.resetRuntimesForTest()
        scope = SessionScope("t1", "s-runtime")
        runtime = rw.WindowsRealtimeRuntime(
            scope, manager=_Mgr(), fps=20.0, max_edge=64, enableAudio=False,
        )
        status = runtime.start()
        assert status["session"]["state"] == "active"
        deadline = time.monotonic() + 0.6
        while runtime.status()["runtime"]["frame_updates"] < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        mid = runtime.status()
        assert mid["runtime"]["frame_updates"] >= 2
        assert mid["frames"]["frames_delivered"] >= 2
        assert mid["frames"]["frames_captured"] >= 2
        assert mid["media_policy"]["persist_frames"] is False
        assert rw.activeRuntimeSummary("t1", "s-runtime")["state"] == "active"
        paused = runtime.pause("test_pause")
        assert paused["session"]["state"] == "paused"
        time.sleep(0.08)
        resumed = runtime.resume()
        assert resumed["resumed"] is True
        assert resumed["status"]["session"]["state"] == "active"
        deadline = time.monotonic() + 0.6
        base_updates = runtime.status()["runtime"]["frame_updates"]
        while runtime.status()["runtime"]["frame_updates"] <= base_updates and time.monotonic() < deadline:
            time.sleep(0.01)
        assert runtime.status()["runtime"]["frame_updates"] > base_updates, "resume 后连续帧应重启"
        stopped = runtime.stop("done")
        assert stopped["session"]["state"] == "stopped"
        assert rw.activeRuntimeSummary("t1", "s-runtime") is None
        dumped = json.dumps(stopped, ensure_ascii=False, default=str)
        assert "base64" not in dumped
        rw.resetRuntimesForTest()

    @pytest.mark.asyncio
    async def testRuntimePumpOnceDispatchesProviderAction(self):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use import realtime_windows as rw
        from neurova.computer_use.scoped_state import SessionScope

        rw.resetRuntimesForTest()
        calls = []

        async def dispatcher(tool, params):
            calls.append((tool, params))
            return {"success": True}

        provider = rs.LocalDuplexProvider()
        runtime = rw.WindowsRealtimeRuntime(
            SessionScope("t1", "s-pump"), provider=provider,
            actionDispatcher=dispatcher, enableFrames=False, enableAudio=False,
        )
        runtime.start()
        provider.queueAction("computer_type", {"text": "pump"})
        out = await runtime.pumpOnce()
        assert calls == [("computer_type", {"text": "pump"})]
        assert out["actions"] and out["actions"][0]["dispatched"] is True
        runtime.stop("done")
        rw.resetRuntimesForTest()

    @pytest.mark.asyncio
    async def testRuntimeVoiceAudioStopContinueThroughTranscriber(self):
        from neurova.computer_use import realtime_windows as rw
        from neurova.computer_use.scoped_state import SessionScope

        rw.resetRuntimesForTest()
        runtime = rw.WindowsRealtimeRuntime(
            SessionScope("t1", "s-voice"), enableFrames=False, enableAudio=False,
        )
        runtime.start()
        paused = await runtime.submitVoiceAudio(
            b"fake-pcm", transcriber=lambda _b: {"text": "暂停一下"},
        )
        assert paused["outcome"]["action"] == "pause"
        assert runtime.session.status()["state"] == "paused"
        resumed = await runtime.submitVoiceAudio(
            b"fake-pcm", transcriber=lambda _b: {"text": "繼續執行"},
        )
        assert resumed["outcome"]["action"] == "resume"
        assert runtime.session.status()["state"] == "active"
        runtime.stop("done")
        rw.resetRuntimesForTest()

    @pytest.mark.asyncio
    async def testSessionFailsHonestlyWhenProviderDisconnects(self):
        """provider 断线：会话须如实转 failed 并拒收输入，不得停留在 active 空转。"""
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        class _DyingProvider(rs.LocalDuplexProvider):
            alive = True

            def liveness(self):
                return {"alive": self.alive, "reason": "" if self.alive else "connection_lost"}

        provider = _DyingProvider()
        session = rs.RealtimeSession(SessionScope("t1", "s-live"), provider=provider)
        session.start()
        assert session.state() == "active"
        provider.alive = False
        await session.step()
        assert session.state() == "failed"
        reason = session.status()["reason"]
        assert "provider_disconnected" in reason and "connection_lost" in reason
        outcome = session.pushVideoFrame(
            rs.VideoFrame(1, 0.0, 4, 4, "image/jpeg", b"f")
        )
        assert outcome["accepted"] is False
        session.stop("done")

    @pytest.mark.asyncio
    async def testRuntimeReclaimsCaptureWhenSessionEndsByItself(self):
        """会话自行终止（provider 断线/失败）后泵送退出：采集须回收，不留无人消费的流。"""
        from neurova.computer_use import realtime_windows as rw
        from neurova.computer_use.scoped_state import SessionScope

        class _Mgr:
            def captureScreenImage(self):
                return Image.new("RGB", (96, 60), (30, 40, 50))

            def screen_metadata(self):
                return None

        rw.resetRuntimesForTest()
        scope = SessionScope("t1", "s-reclaim")
        runtime = rw.WindowsRealtimeRuntime(
            scope, manager=_Mgr(), fps=20.0, max_edge=64, enableAudio=False,
        )
        runtime.start()
        deadline = time.monotonic() + 0.6
        while runtime.status()["runtime"]["frame_updates"] < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert runtime.status()["frames"]["running"] is True
        # 模拟 provider 侧终止（断线由会话存活度检查置 failed）
        runtime.session.stop("provider_disconnected:connection_lost")
        await runtime.pumpLoop()
        after = runtime.status()
        assert after["frames"]["running"] is False
        assert after["runtime"]["started"] is False
        assert rw.getActiveRuntime("t1", "s-reclaim") is None
        assert after["session"]["reason"] == "provider_disconnected:connection_lost"
        rw.resetRuntimesForTest()

    def testRuntimeDoesNotStartCaptureWhenProviderConnectFails(self):
        """provider 连接被拒：会话 failed 如实回报，不起采集、不登记运行时。"""
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use import realtime_windows as rw
        from neurova.computer_use.scoped_state import SessionScope

        class _RefusingProvider(rs.LocalDuplexProvider):
            def connect(self, config=None):
                raise ConnectionError("refused")

        class _Mgr:
            def captureScreenImage(self):
                return Image.new("RGB", (96, 60), (30, 40, 50))

            def screen_metadata(self):
                return None

        rw.resetRuntimesForTest()
        runtime = rw.WindowsRealtimeRuntime(
            SessionScope("t1", "s-refuse"), provider=_RefusingProvider(),
            manager=_Mgr(), fps=20.0, max_edge=64, enableAudio=False,
        )
        status = runtime.start()
        assert status["session"]["state"] == "failed"
        assert "connect_failed" in status["session"]["reason"]
        assert status["frames"]["running"] is False
        assert status["runtime"]["started"] is False
        assert rw.getActiveRuntime("t1", "s-refuse") is None
        rw.resetRuntimesForTest()


class TestSessionSafetyWiring:
    @pytest.mark.asyncio
    async def testBlockedActionNeverReachesDispatcherAndReviewApprovalAllows(self, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        monkeypatch.setenv("NEUROVA_CU_POLICY_JSON", json.dumps({"blocked_apps": ["Notepad"]}))
        monkeypatch.setattr(
            "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad"
        )
        calls = []

        async def dispatcher(tool, params):
            calls.append((tool, params))
            return {"success": True}

        session = rs.RealtimeSession(
            SessionScope("t1", "s-block"), actionDispatcher=dispatcher,
        )
        events = []
        session.bindEventSink(events.append)
        session.start()
        blocked = await session.dispatchAction("computer_type", {"text": "hello"})
        assert blocked["dispatched"] is False and blocked["code"] == "policy_blocked"
        assert calls == []
        assert any(
            e["kind"] == "safety_verdict" and e["payload"]["code"] == "policy_blocked"
            for e in events
        )
        assert session.slo().summary()["actions"]["blocked"] == 1

        monkeypatch.delenv("NEUROVA_CU_POLICY_JSON", raising=False)
        review = await session.dispatchAction("computer_type", {"text": "请发送邮件"})
        assert review["dispatched"] is False and review["code"] == "review_required"
        assert review["review_id"] and calls == []
        approved = session.approveReview(review["review_id"], approver="local_user")
        assert approved["approved"] is True
        retry = await session.dispatchAction(
            "computer_type", {"text": "请发送邮件"}, reviewId=review["review_id"],
        )
        assert retry["dispatched"] is True
        assert calls == [("computer_type", {"text": "请发送邮件"})]

    @pytest.mark.asyncio
    async def testInFlightActionInterruptedByVoiceStop(self):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def slowDispatcher(tool, params):
            started.set()
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return {"success": True}

        session = rs.RealtimeSession(
            SessionScope("t1", "s-interrupt"), actionDispatcher=slowDispatcher,
        )
        session.start()
        task = asyncio.create_task(session.dispatchAction("computer_type", {"text": "slow"}))
        await started.wait()
        out = await session.handleVoiceTranscript("暂停一下", final=True)
        assert out["action"] == "pause"
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled.is_set()
        assert session.slo().summary()["actions"]["interrupted"] == 1
        assert session.slo().summary()["barge_in_stop_ms"]["count"] == 1
