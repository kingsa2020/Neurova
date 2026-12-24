# -*- coding: utf-8 -*-
"""B5 · 能力驱动流式观察 / 语音 / 覆盖层 lane。

验收：
- 无实时能力（含只有 audio/video 理解位）自动回退 fast/slow 且不启动采集；
- 显式 realtime 协议 + 权限/开关允许才启用；`NEUROVA_CU_STREAM/VOICE=off` 回退；
- 流式帧源只接受 SessionScope（跨租户隔离）、变化门控、≤1fps、裁剪/降采样、
  TurnVisionBudget(source="stream") 封顶、Stop/Esc/取消/暂停止流、元数据无 base64、
  不落盘/不进日志；
- 语音复用既有 voice_pipeline + steer：半句不执行、本地命令同入口、未命中回
  原 chat 入口、中途新指令自动 steer、TTS 可选、原始音频不落盘；
- 覆盖层四形状标记 + 文本/坐标退化 + 既有 computer_action 通道载荷（无像素）。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_pause
from neurova.computer_use import fast_commands
from neurova.computer_use import frame_cache as fc
from neurova.computer_use import mode_resolver as mr
from neurova.computer_use import overlay
from neurova.computer_use import stream_lane as sl
from neurova.computer_use import voice_lane as vl
from neurova.computer_use.scoped_state import SessionScope
from neurova.core import turn_context as tc


def _png(color=(255, 255, 255), size=(64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class _FakeManager:
    def __init__(self, frames):
        self.frames = list(frames)
        self.calls = 0

    def screenshot(self):
        self.calls += 1
        idx = min(self.calls - 1, len(self.frames) - 1)
        return self.frames[idx]

    def screen_metadata(self):
        return {}


class _FakePipeline:
    def __init__(self, text="scroll down", *, error=None, audio=b"tts-audio"):
        self.text = text
        self.error = error
        self.audio = audio
        self.asr_calls = []
        self.tts_calls = []

    async def process_asr(self, audio_data, **kwargs):
        self.asr_calls.append((audio_data, kwargs))
        return SimpleNamespace(
            text=self.text, error=self.error, confidence=0.9,
            language="zh", engine="fake", emotion={"label": "calm"},
        )

    async def process_tts(self, text, **kwargs):
        self.tts_calls.append((text, kwargs))
        return SimpleNamespace(error=self.error, audio_data=self.audio)


class _FakeExec:
    def __init__(self, result=None):
        self.calls = []
        self.result = result if result is not None else {
            "success": True, "mode": "fast", "mode_reason": "local_command",
            "anchor": {"action_result": ar.build(
                "global_input", "unverifiable", delivery="foreground", retry="reobserve"
            )},
            "followups": [], "batch_effect": "unverifiable",
            "completion": "unverifiable", "next_hint": "",
        }

    async def execute(self, toolName, params):
        self.calls.append((toolName, params, mr.inLocalCommandScope()))
        return dict(self.result)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    fc.resetForTest()
    tc.resetTurnComputerState()
    tc.resetTurnPerceptionImage()
    desktop_pause.resetForTest()
    monkeypatch.delenv("NEUROVA_CU_STREAM", raising=False)
    monkeypatch.delenv("NEUROVA_CU_VOICE", raising=False)
    yield
    fc.resetForTest()
    tc.resetTurnPerceptionImage()
    desktop_pause.resetForTest()


def _facts(**kwargs):
    from neurova.llm.model_facts import ModelCapabilityFacts

    base = dict(
        provider_id="p", model="m", capabilities=("text", "tool_use"),
        tool_use=True, vision=True, context_window=128000, realtime=True,
        evidence={"realtime": "metadata"},
    )
    base.update(kwargs)
    return ModelCapabilityFacts(**base)


class TestCapabilityGate:
    def test_audioVideoUnderstandingAloneIsNotRealtime(self):
        from neurova.llm import model_facts as mf
        from neurova.llm.model_facts import ModelRef

        class _Provider:
            id = "p"
            models = ["m-av", "m-real"]
            default_model = "m-av"
            model_metadata = {
                "m-av": {"capabilities": ["text", "audio", "video", "tool_use"]},
                "m-real": {"realtime": True},
            }

        class _PM:
            def get_provider(self, pid):
                return _Provider()

            def list_providers(self):
                return [_Provider()]

            def get_active_model(self):
                return None

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(mf, "_getProviderManager", lambda: _PM())
        try:
            assert mf.modelCapabilityFacts(ModelRef("p", "m-av")).realtime is False
            assert mf.modelCapabilityFacts(ModelRef("p", "m-real")).realtime is True
        finally:
            monkeypatch.undo()

    def test_noRealtimeCapabilityFallsBackWithoutCapture(self):
        mgr = _FakeManager([_png()])
        out = sl.resolveStreamLane(
            facts=_facts(realtime=False), permissionGranted=True, manager=mgr,
        )
        assert out["available"] is False
        assert out["reason"] == "no_realtime_capability"
        assert out["fallback"] == "fast_slow"
        assert mgr.calls == 0, "无实时能力不得启动任何采集（不伪装流式）"

    def test_realtimeWithPermissionEnablesLane(self):
        out = sl.resolveStreamLane(
            facts=_facts(), permissionGranted=True, env={"NEUROVA_CU_STREAM": "on"},
        )
        assert out["available"] is True
        assert out["mode"] == "realtime_stream"
        assert out["reason"] == "realtime_protocol_ready"
        assert out["fallback"] == ""
        assert out["max_fps"] == 1.0
        assert out["voice_available"] is True

    def test_envOffAndPermissionDeniedDisable(self):
        off = sl.resolveStreamLane(
            facts=_facts(), permissionGranted=True, env={"NEUROVA_CU_STREAM": "off"},
        )
        assert off["available"] is False and off["reason"] == "stream_disabled"
        denied = sl.resolveStreamLane(
            facts=_facts(), permissionGranted=False, env={},
        )
        assert denied["available"] is False and denied["reason"] == "permission_denied"
        assert denied["fallback"] == "fast_slow"
        voiceOff = sl.resolveStreamLane(
            facts=_facts(), permissionGranted=True,
            env={"NEUROVA_CU_VOICE": "off"},
        )
        assert voiceOff["voice_available"] is False
        assert sl.streamEnabled({"NEUROVA_CU_STREAM": "0"}) is False
        assert sl.voiceEnabled({"NEUROVA_CU_VOICE": "false"}) is False

    def test_defaultPermissionUsesCapabilityProbe(self, monkeypatch):
        from neurova.computer_use import capability_state as cs

        monkeypatch.setattr(cs, "reading", lambda name, **kw: cs.CapabilityReading(
            name, cs.CAP_AVAILABLE, cs.OWNER_AGENT, "ok"))
        ok = sl.resolveStreamLane(facts=_facts(), env={}, manager=object())
        assert ok["available"] is True
        monkeypatch.setattr(cs, "reading", lambda name, **kw: cs.CapabilityReading(
            name, cs.CAP_NOT_CONFIGURED, cs.OWNER_HOST, "missing"))
        bad = sl.resolveStreamLane(facts=_facts(), env={}, manager=object())
        assert bad["available"] is False
        assert bad["reason"] == "system_permission_missing"


class TestPrepareFrameAndStreamLane:
    def test_prepareStreamFrameCropsAndDownscales(self):
        png = _png(size=(200, 100))
        cropped = sl.prepareStreamFrame(png, region={"x": 10, "y": 5, "width": 80, "height": 40})
        assert cropped is not None
        with Image.open(io.BytesIO(cropped)) as img:
            assert img.size == (80, 40)
        scaled = sl.prepareStreamFrame(png, max_edge=100)
        with Image.open(io.BytesIO(scaled)) as img:
            assert max(img.size) == 100
        assert sl.prepareStreamFrame(png, region={"x": 0, "y": 0, "width": 0, "height": 1}) is None
        assert sl.prepareStreamFrame(b"not-png", max_edge=50) is None
        assert sl.prepareStreamFrame(None) is None

    def test_requiresSessionScope(self):
        with pytest.raises(TypeError):
            sl.StreamFrameLane("t1:s1", _FakeManager([_png()]))

    def test_changeGatedFpsBudgetAndPrivacy(self, monkeypatch, caplog):
        monkeypatch.setattr(tc, "_resolveVisionBudgetLimit", lambda: 2)
        tc.resetTurnPerceptionImage()
        scope = SessionScope("t1", "s1")
        mgr = _FakeManager([_png((255, 255, 255)), _png((255, 255, 255)), _png((0, 0, 0))])
        clock = iter([0.0, 0.4, 1.1, 2.2])
        received = []
        sources = []
        origRequest = tc.requestTurnVision

        def spyingRequest(b64, source, **kw):
            sources.append(source)
            return origRequest(b64, source, **kw)

        monkeypatch.setattr(tc, "requestTurnVision", spyingRequest)
        lane = sl.StreamFrameLane(
            scope, mgr, max_fps=10.0, onFrame=lambda payload, info: received.append((payload, info)),
            clock=lambda: next(clock),
        )
        assert lane.max_fps == 1.0, "硬上限 1fps"

        first = lane.emitIfChanged()
        assert first["sent"] is True and first["reason"] == "changed"
        assert mgr.calls == 1
        assert "base64" not in json.dumps(first)
        assert first["bytes"] > 0 and first["width"] == 64

        throttled = lane.emitIfChanged()
        assert throttled["sent"] is False and throttled["reason"] == "throttled"
        assert mgr.calls == 1, "节流窗口内不抓帧"

        unchanged = lane.emitIfChanged()
        assert unchanged["sent"] is False and unchanged["reason"] == "unchanged"
        assert mgr.calls == 2

        changed = lane.emitIfChanged()
        assert changed["sent"] is True
        assert mgr.calls == 3
        assert sources == ["stream", "stream"]
        assert tc.turnPerceptionGivenCount() == 2
        assert len(received) == 2
        assert received[0][0]["source"] == "stream"
        assert received[0][0]["base64"] == base64.b64encode(_png((255, 255, 255))).decode("ascii")
        assert "base64" not in json.dumps(changed)
        assert received[0][0]["base64"] not in json.dumps(received[0][1])
        assert received[0][0]["base64"] not in caplog.text

        # 预算封顶：下一帧（新时钟/新变化）被 TurnVisionBudget 拒绝
        lane._clock = lambda: 3.5
        mgr.frames = [_png((255, 0, 0))]
        mgr.calls = 0
        capped = lane.emitIfChanged()
        assert capped["sent"] is False and capped["reason"] == "budget_exhausted"
        assert tc.turnPerceptionGivenCount() == 2

    def test_firstFrameWithCropAndDownscaleInfo(self, monkeypatch):
        monkeypatch.setattr(tc, "_resolveVisionBudgetLimit", lambda: 1)
        tc.resetTurnPerceptionImage()
        scope = SessionScope("t1", "s1")
        mgr = _FakeManager([_png(size=(200, 100))])
        lane = sl.StreamFrameLane(
            scope, mgr, region={"x": 0, "y": 0, "width": 100, "height": 50},
            max_edge=50, clock=lambda: 0.0,
        )
        out = lane.emitIfChanged()
        assert out["sent"] is True
        assert max(out["width"], out["height"]) <= 50

    def test_stopCancelPause(self, monkeypatch):
        scope = SessionScope("t1", "s1")
        mgr = _FakeManager([_png(), _png((1, 1, 1)), _png((2, 2, 2))])
        lane = sl.StreamFrameLane(scope, mgr, clock=lambda: 100.0)
        lane.stop("esc")
        out = lane.emitIfChanged()
        assert out["sent"] is False and out["reason"] == "esc"
        assert mgr.calls == 0

        class _Tok:
            def cancelled(self):
                return True

        monkeypatch.setattr("neurova.core.cancel_token.getTurnCancelToken", lambda: _Tok())
        lane2 = sl.StreamFrameLane(scope, mgr, clock=lambda: 100.0)
        assert lane2.emitIfChanged()["reason"] == "cancelled"
        assert mgr.calls == 0
        monkeypatch.setattr("neurova.core.cancel_token.getTurnCancelToken", lambda: None)
        desktop_pause.pauseSession("t1", "s1", "user")
        lane3 = sl.StreamFrameLane(scope, mgr, clock=lambda: 100.0)
        assert lane3.emitIfChanged()["reason"] == "paused"
        assert mgr.calls == 0

    def test_crossTenantIsolation(self):
        scopeA = SessionScope("tenant-a", "s1")
        scopeB = SessionScope("tenant-b", "s1")
        mgr = _FakeManager([_png(), _png((0, 0, 0))])
        laneA = sl.StreamFrameLane(scopeA, mgr, clock=lambda: 0.0)
        out = laneA.emitIfChanged()
        assert out["sent"] is True
        stored = fc.getFrame(scopeA, out["frame_id"])
        assert stored is not None
        assert fc.getFrame(scopeB, out["frame_id"]) is None
        assert fc.latestFrame(scopeB) is None


class TestVoiceLane:
    def test_completeUtteranceGate(self):
        assert vl.isCompleteUtterance("scroll down", final=True) is True
        assert vl.isCompleteUtterance("打开记事本", final=True) is True
        assert vl.isCompleteUtterance("scroll down", final=False) is False
        assert vl.isCompleteUtterance("", final=True) is False
        assert vl.isCompleteUtterance("type hello and", final=True) is False
        assert vl.isCompleteUtterance("打开然后", final=True) is False
        assert vl.isCompleteUtterance("输入你好，", final=True) is False
        assert vl.isCompleteUtterance('输入 "未闭合', final=True) is False
        assert vl.isCompleteUtterance("输入（未闭合", final=True) is False

    @pytest.mark.asyncio
    async def test_asrReuseHalfSentenceNoActionAndNoAudioInResult(self, caplog):
        pipeline = _FakePipeline(text="帮我打开然后")
        ex = _FakeExec()
        out = await vl.processVoiceTurn(
            b"raw-audio-bytes", pipeline=pipeline, executor=ex,
            tenantId="t1", sessionKey="s1", final=True,
        )
        assert out["handled"] is False and out["executed"] is False
        assert out["reason"] == "incomplete_utterance"
        assert pipeline.asr_calls and pipeline.asr_calls[0][0] == b"raw-audio-bytes"
        assert ex.calls == [], "半句不得触发任何动作"
        assert "raw-audio-bytes" not in json.dumps(out, ensure_ascii=False, default=str)
        assert "raw-audio-bytes" not in caplog.text

    @pytest.mark.asyncio
    async def test_asrFailureAndEnvOff(self, monkeypatch):
        pipeline = _FakePipeline(error="asr_down")
        out = await vl.processVoiceTurn(b"a", pipeline=pipeline, final=True)
        assert out["handled"] is False and out["reason"] == "asr_failed"
        monkeypatch.setenv("NEUROVA_CU_VOICE", "off")
        out2 = await vl.processVoiceTurn(b"a", pipeline=pipeline, final=True)
        assert out2["reason"] == "voice_disabled"
        assert len(pipeline.asr_calls) == 1, "关闭后不再调 ASR"

    @pytest.mark.asyncio
    async def test_voiceCompleteTextHitsLocalCommandSameEntry(self):
        pipeline = _FakePipeline(text="scroll down")
        ex = _FakeExec()
        out = await vl.processVoiceTurn(
            b"audio", pipeline=pipeline, executor=ex,
            tenantId="t1", sessionKey="s1", final=True,
        )
        assert out["handled"] is True
        assert out["action"] == "local_command" and out["executed"] is True
        assert out["text"] == "scroll down"
        assert out["result"]["anchor"]["action_result"]["effect"] == "unverifiable"
        assert "本地命令" in out["reply"]
        assert ex.calls == [("computer_fast", {
            "anchor": {"action": "scroll", "scroll_y": -3}, "followups": [],
        }, True)]
        # 文字走同一入口函数得到同样分发
        outText = await vl.handleVoiceText("scroll down", executor=_FakeExec(), sessionKey="s1")
        assert outText["action"] == "local_command"

    @pytest.mark.asyncio
    async def test_voiceMissReturnsNeedsAgentOriginalEntry(self):
        pipeline = _FakePipeline(text="帮我整理一下桌面文件")
        ex = _FakeExec()
        out = await vl.processVoiceTurn(
            b"audio", pipeline=pipeline, executor=ex, sessionKey="s1",
        )
        assert out["handled"] is False and out["needs_agent"] is True
        assert out["executed"] is False
        assert ex.calls == []
        assert out["text"] == "帮我整理一下桌面文件"

    @pytest.mark.asyncio
    async def test_midTurnNewInstructionAutoSteers(self):
        from neurova.core.steer_queue import (
            get_active_turn_registry,
            get_steer_queue,
            reset_active_turn_registry,
            reset_steer_queue,
        )

        reset_steer_queue()
        reset_active_turn_registry()
        get_active_turn_registry().markStarted("s-steer")
        try:
            pipeline = _FakePipeline(text="scroll down")
            ex = _FakeExec()
            out = await vl.processVoiceTurn(
                b"audio", pipeline=pipeline, executor=ex, sessionKey="s-steer",
            )
            assert out["handled"] is True and out["action"] == "steered"
            assert out["executed"] is False
            assert ex.calls == []
            assert get_steer_queue().pending("s-steer") == 1
            assert get_steer_queue().drain("s-steer") == ["scroll down"]
        finally:
            reset_steer_queue()
            reset_active_turn_registry()

    @pytest.mark.asyncio
    async def test_ttsOptionalAndDisabled(self, monkeypatch):
        pipeline = _FakePipeline(audio=b"audio-out")
        out = await vl.synthesizeVoiceReply("完成", pipeline=pipeline)
        assert out == b"audio-out"
        assert pipeline.tts_calls and pipeline.tts_calls[0][0] == "完成"
        monkeypatch.setenv("NEUROVA_CU_VOICE", "off")
        assert await vl.synthesizeVoiceReply("完成", pipeline=pipeline) is None


class TestOverlayContract:
    def test_statusCarriesRealtimeLaneFallback(self, monkeypatch):
        from neurova.tool_layers.computer_insight_tools import ComputerInsightToolsMixin

        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        monkeypatch.setattr(
            mr, "statusBlock", lambda **kw: {"mode": "fast", "reason": "test"}
        )
        monkeypatch.setattr(
            sl, "resolveStreamLane",
            lambda **kw: {"available": False, "mode": "fallback",
                          "reason": "no_realtime_capability", "fallback": "fast_slow"},
        )

        class Dummy(ComputerInsightToolsMixin):
            def __init__(self):
                self._agent = SimpleNamespace(current_session_id="s1")

            def _agent_identity(self):
                return "u1", "a1"

        out = asyncio.run(Dummy()._execute_computer_status({}))
        assert out["realtime_lane"]["available"] is False
        assert out["realtime_lane"]["fallback"] == "fast_slow"
        assert out["realtime_lane"]["reason"] == "no_realtime_capability"
    def test_fourShapesNormalizeAndSummarize(self):
        point = overlay.normalizeOverlayMark("point", {"x": 10, "y": 20}, label="保存")
        box = overlay.normalizeOverlayMark("box", {"x": 1, "y": 2, "width": 30, "height": 40}, label="区域")
        circle = overlay.normalizeOverlayMark("circle", {"x": 5, "y": 6, "radius": 12})
        arrow = overlay.normalizeOverlayMark("arrow", {
            "from_x": 1, "from_y": 2, "to_x": 30, "to_y": 40,
        }, label="拖动")
        assert point["shape"] == "point" and point["label"] == "保存"
        assert "10.0" in overlay.overlaySummary(point)
        assert "保存" in overlay.overlaySummary(point)
        assert "30.0" in overlay.overlaySummary(box)
        assert "r=12.0" in overlay.overlaySummary(circle)
        assert "→" in overlay.overlaySummary(arrow)
        for mark in (point, box, circle, arrow):
            payload = overlay.buildOverlayPayload(mark)
            assert payload and payload["marks"] == [mark]
            dumped = json.dumps(payload, ensure_ascii=False)
            assert "base64" not in dumped and "png" not in dumped.lower()
        assert overlay.normalizeOverlayMark("point", {}) is None
        assert overlay.normalizeOverlayMark("box", {"x": 1, "y": 2, "width": 0, "height": 3}) is None
        assert overlay.normalizeOverlayMark("circle", {"x": 1, "y": 2, "radius": -1}) is None
        assert overlay.normalizeOverlayMark("bogus", {"x": 1, "y": 2}) is None
        assert overlay.buildOverlayPayload(None) is None

    @pytest.mark.asyncio
    async def test_pointAtCarriesOverlayAndEventPayload(self, monkeypatch):
        from neurova.tool_executor import ToolExecutor

        class _FakeUia:
            def snapshot(self, *a, **k):
                return {"success": True, "elements": [
                    {"name": "确定按钮", "role": "button",
                     "rect": {"x": 10, "y": 20, "w": 40, "h": 20}},
                ]}

        monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: _FakeManager([_png()]))
        monkeypatch.setattr(ToolExecutor, "_desktop_uia", lambda self: _FakeUia())
        inst = ToolExecutor.__new__(ToolExecutor)
        inst._agent = SimpleNamespace(llm_client=None, current_session_id="s1")
        events = []
        originalEmit = ToolExecutor._emit_computer_event

        async def fakeEmit(self, tool_name, params, result, **kwargs):
            events.append((tool_name, result))

        monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fakeEmit)
        out = await inst._execute_computer_point_at({"target_description": "确定按钮"})
        assert out["success"] is True and out["state"] == "measured"
        assert out["x"] == 30 and out["y"] == 30
        assert out["overlay"]["marks"][0]["shape"] == "point"
        assert "确定按钮" in out["overlay"]["summary"]
        assert events and events[0][1]["overlay"]["marks"][0]["x"] == 30

        captured = []

        class _FakeMgr:
            def register_or_create_session(self, **kw):
                return None

            async def broadcast_event(self, session_id, event):
                captured.append((session_id, event))
                return 1

        monkeypatch.setattr(
            "neurova.sync.session_sync_manager.get_session_sync_manager",
            lambda: _FakeMgr(),
        )
        await originalEmit(
            inst, "computer_point_at", {"target_description": "确定按钮"},
            {"success": True, "overlay": out["overlay"]},
        )
        assert captured
        event = captured[0][1]
        payload = getattr(event, "payload", event)
        assert payload["overlay"]["summary"] == out["overlay"]["summary"]
        assert "base64" not in json.dumps(payload, ensure_ascii=False)
        assert payload["summary"] == out["overlay"]["summary"]

    def test_describeActionCoversFastProbeAndPointAt(self):
        from neurova.tool_layers.computer_tools import describe_computer_action

        point = describe_computer_action(
            "computer_point_at", {"target_description": "确定按钮"}
        )
        assert "定位屏幕目标" in point and "确定按钮" in point
        probe = describe_computer_action("computer_probe", {"app": "notepad"})
        assert "只读探针" in probe and "notepad" in probe
        fast = describe_computer_action(
            "computer_fast",
            {
                "anchor": {"action": "type", "text": "hello"},
                "followups": [{"action": "key", "key": "enter"}],
            },
        )
        assert "快速执行" in fast and "键入文本" in fast and "按下按键" in fast
