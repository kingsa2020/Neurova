# -*- coding: utf-8 -*-
"""真实时 provider 适配层（OpenAI Realtime-compatible WebSocket）契约测试。

红灯锚点（实现前应失败）：`neurova.computer_use.realtime_providers` 不存在，
`model_facts` 尚未识别嵌套 `metadata.type == "realtime"`（opencode gpt-live-1）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from types import SimpleNamespace

import pytest
import websockets.sync.server as ws_sync


class _LocalRealtimeServer:
    """本地 WebSocket 服务：按 OpenAI Realtime-compatible 事件协议回放脚本。"""

    def __init__(self, responder=None):
        self.events = []
        self.connections = []
        self.headers = []
        self.paths = []
        self._responder = responder
        self._lock = threading.Lock()
        self._server = None
        self._thread = None

    def _handler(self, conn):
        with self._lock:
            self.connections.append(conn)
            try:
                self.paths.append(conn.request.path)
                self.headers.append({k.lower(): v for k, v in conn.request.headers.items()})
            except Exception:  # noqa: BLE001
                pass
        try:
            for raw in conn:
                try:
                    event = json.loads(raw)
                except Exception:
                    continue
                with self._lock:
                    self.events.append(event)
                if callable(self._responder):
                    try:
                        replies = self._responder(event, conn, self)
                    except Exception:  # noqa: BLE001
                        replies = None
                    for reply in replies or ():
                        if reply is not None:
                            conn.send(json.dumps(reply, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass

    def start(self):
        self._server = ws_sync.serve(self._handler, "127.0.0.1", 0)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.port = int(self._server.socket.getsockname()[1])
        return self

    def push(self, event):
        with self._lock:
            conns = list(self.connections)
        for conn in conns:
            try:
                conn.send(json.dumps(event, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                pass

    def waitFor(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                snapshot = list(self.events)
            found = [ev for ev in snapshot if predicate(ev)]
            if found:
                return found
            time.sleep(0.01)
        with self._lock:
            snapshot = list(self.events)
        raise AssertionError(f"等待事件超时；已见: {[e.get('type') for e in snapshot]}")

    def stop(self):
        try:
            with self._lock:
                conns = list(self.connections)
            for conn in conns:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
            if self._server is not None:
                self._server.shutdown()
        finally:
            self._server = None


@pytest.fixture(autouse=True)
def _cleanEnv(monkeypatch):
    for name in ("NEUROVA_REALTIME_WS_URL", "NEUROVA_REALTIME_BASE_URL",
                 "NEUROVA_REALTIME_MODEL", "NEUROVA_REALTIME_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    from neurova.computer_use import desktop_pause
    from neurova.core import cancel_token

    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    yield
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()


def _frame(payload=b"\xff\xd8jpeg-bytes"):
    from neurova.computer_use.realtime_session import VideoFrame

    return VideoFrame(
        seq=0, ts=1.25, width=640, height=360, mime="image/jpeg",
        payload=payload, region=None, monitor="0",
    )


def _audio(payload=b"\x00\x01" * 320):
    from neurova.computer_use.realtime_session import AudioChunk

    return AudioChunk(
        seq=0, ts=1.3, sampleRate=16000, channels=1, format="pcm16", payload=payload,
    )


class TestRealtimeMetadataFacts:
    def testNestedRealtimeMetadataAndLiveApiRecognized(self, monkeypatch):
        from neurova.llm import model_facts as mf
        from neurova.llm.model_facts import ModelRef

        class _Provider:
            id = "opencode"
            models = ["gpt-live-1", "chat-plain"]
            default_model = "gpt-live-1"
            model_metadata = {
                "gpt-live-1": {
                    "id": "gpt-live-1",
                    "capabilities": ["text", "tool_use"],
                    "metadata": {
                        "type": "realtime",
                        "recommended_api": "live",
                        "api": {"live": {"base_url": "https://opencode.ai/inference/openai/v1"}},
                    },
                },
                "chat-plain": {
                    "id": "chat-plain",
                    "capabilities": ["text", "audio", "video"],
                },
            }

        class _PM:
            def get_provider(self, pid):
                return _Provider()

            def list_providers(self):
                return [_Provider()]

            def get_active_model(self):
                return None

        monkeypatch.setattr(mf, "_getProviderManager", lambda: _PM())
        live = mf.modelCapabilityFacts(ModelRef("opencode", "gpt-live-1"))
        assert live.realtime is True
        assert live.evidence.get("realtime") == "metadata"
        plain = mf.modelCapabilityFacts(ModelRef("opencode", "chat-plain"))
        assert plain.realtime is False


class TestOpenAIRealtimeWSProvider:
    def testBuildUrlAndConnectionHandshake(self):
        from neurova.computer_use.realtime_providers import (
            OpenAIRealtimeWSProvider,
            buildRealtimeWsUrl,
        )
        from neurova.computer_use.realtime_session import RealtimeSession
        from neurova.computer_use.scoped_state import SessionScope

        assert buildRealtimeWsUrl(
            "https://example.com/v1", "gpt-live-1"
        ) == "wss://example.com/v1/realtime?model=gpt-live-1"
        assert buildRealtimeWsUrl(
            "http://127.0.0.1:9000/v1/", "gpt-live-1.1"
        ) == "ws://127.0.0.1:9000/v1/realtime?model=gpt-live-1.1"
        assert buildRealtimeWsUrl(
            "", "m", url="ws://127.0.0.1:1234/realtime?model=x"
        ) == "ws://127.0.0.1:1234/realtime?model=x"

        server = _LocalRealtimeServer().start()
        try:
            provider = OpenAIRealtimeWSProvider(
                baseUrl=f"http://127.0.0.1:{server.port}/v1",
                model="gpt-live-1",
                apiKey="sk-test-secret",
                instructions="你是实时电脑助手",
                headers={"X-Tenant": "t1"},
            )
            session = RealtimeSession(SessionScope("t1", "s-ws"), provider=provider)
            session.start()
            try:
                server.waitFor(lambda ev: ev.get("type") == "session.update")
                assert server.paths and server.paths[0].endswith("/v1/realtime?model=gpt-live-1")
                headers = server.headers[0]
                assert headers.get("authorization") == "Bearer sk-test-secret"
                assert headers.get("x-tenant") == "t1"
                update = server.waitFor(lambda ev: ev.get("type") == "session.update")[0]
                sess = update.get("session") or {}
                assert sess.get("model") == "gpt-live-1"
                assert sess.get("instructions") == "你是实时电脑助手"
                assert sess.get("input_audio_format") == "pcm16"
                assert isinstance(sess.get("tools"), list) and sess.get("tools")
                stats = provider.statsSnapshot()
                dumped = json.dumps(stats, ensure_ascii=False)
                assert "sk-test-secret" not in dumped
                assert stats["connected"] is True and stats["transport"] == "websocket"
            finally:
                session.stop("done")
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def testSendVideoAudioTextAndToolCallDispatchWithToolOutput(self):
        from neurova.computer_use.realtime_providers import OpenAIRealtimeWSProvider
        from neurova.computer_use.realtime_session import RealtimeSession
        from neurova.computer_use.scoped_state import SessionScope

        tool_call_payload = {
            "type": "response.output_item.done",
            "item": {
                "type": "function_call",
                "call_id": "call_1",
                "name": "computer_type",
                "arguments": json.dumps({"text": "hi"}, ensure_ascii=False),
            },
        }
        server = _LocalRealtimeServer().start()
        try:
            provider = OpenAIRealtimeWSProvider(
                baseUrl=f"http://127.0.0.1:{server.port}/v1",
                model="gpt-live-1", apiKey="sk-test",
            )
            dispatched = []

            async def dispatcher(tool, params):
                dispatched.append((tool, params))
                return {"success": True, "action_result": {"effect": "confirmed"}}

            session = RealtimeSession(
                SessionScope("t1", "s-tool"), provider=provider,
                actionDispatcher=dispatcher,
            )
            events = []
            session.bindEventSink(events.append)
            session.start()
            try:
                server.waitFor(lambda ev: ev.get("type") == "session.update")
                session.pushVideoFrame(_frame(b"\xff\xd8abc"))
                session.pushAudioChunk(_audio(b"\x01\x02" * 320))
                session.submitText("帮我输入 hi")
                frameEv = server.waitFor(lambda ev: ev.get("type") == "session.input_video.frame")[0]
                assert frameEv.get("format") == "jpeg"
                assert base64.b64decode(frameEv["data"]) == b"\xff\xd8abc"
                audioEv = server.waitFor(lambda ev: ev.get("type") == "input_audio_buffer.append")[0]
                assert base64.b64decode(audioEv["audio"]) == b"\x01\x02" * 320
                itemEv = server.waitFor(
                    lambda ev: ev.get("type") == "conversation.item.create"
                    and ((ev.get("item") or {}).get("content") or [{}])[0].get("type") == "input_text"
                )[0]
                assert itemEv["item"]["content"][0]["text"] == "帮我输入 hi"
                server.waitFor(lambda ev: ev.get("type") == "response.create")

                server.push(tool_call_payload)
                result = await _waitPump(session, provider, lambda: dispatched)
                assert dispatched == [("computer_type", {"text": "hi"})]
                assert result["actions"] and result["actions"][0]["dispatched"] is True
                toolOut = server.waitFor(
                    lambda ev: ev.get("type") == "conversation.item.create"
                    and (ev.get("item") or {}).get("type") == "function_call_output"
                )[0]
                assert toolOut["item"]["call_id"] == "call_1"
                assert "computer_type" in toolOut["item"]["output"] or "success" in toolOut["item"]["output"]
            finally:
                session.stop("done")
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def testSpeechAudioOverlayAndPreResponseSafety(self):
        from neurova.computer_use.realtime_providers import OpenAIRealtimeWSProvider
        from neurova.computer_use.realtime_session import RealtimeSession
        from neurova.computer_use.scoped_state import SessionScope

        pcmOut = b"\x10\x20" * 160
        server = _LocalRealtimeServer().start()
        try:
            provider = OpenAIRealtimeWSProvider(
                baseUrl=f"http://127.0.0.1:{server.port}/v1",
                model="gpt-live-1", apiKey="sk-test",
            )
            session = RealtimeSession(SessionScope("t1", "s-speech"), provider=provider)
            events = []
            audioOut = []
            session.bindEventSink(events.append)
            session.bindAudioSink(audioOut.append)
            session.start()
            try:
                server.waitFor(lambda ev: ev.get("type") == "session.update")
                server.push({"type": "response.output_text.delta", "response_id": "r1", "delta": "好的"})
                server.push({"type": "response.audio.delta", "response_id": "r1",
                             "delta": base64.b64encode(pcmOut).decode("ascii")})
                server.push({"type": "response.done", "response": {"id": "r1"}})
                server.push({"type": "computer.overlay",
                             "command": {"action": "note", "note": {"text": "看这里", "x": 1, "y": 2}}})
                result = await _waitPump(
                    session, provider,
                    lambda: audioOut and session.status()["overlay"]["notes"],
                )
                assert result["speech"] and result["speech"][0]["allowed"] is True
                assert audioOut and audioOut[0]["payload"] == pcmOut
                assert result["overlay"] and result["overlay"]["notes"][0]["text"] == "看这里"
                speechEvents = [e for e in events if e["kind"] == "speech"]
                assert speechEvents and speechEvents[-1]["payload"]["text"] == "好的"

                # 出口安全：含密钥形态的语音/文本响应被拦截
                server.push({"type": "response.output_text.delta", "response_id": "r2",
                             "delta": "密码是 sk-live-abcdef1234567890"})
                server.push({"type": "response.done", "response": {"id": "r2"}})
                await _waitPump(session, provider, lambda: [
                    e for e in events if e["kind"] == "speech"
                    and e["payload"].get("allowed") is False
                ])
                blocked = [e for e in events if e["kind"] == "speech"
                           and e["payload"].get("allowed") is False]
                assert blocked and blocked[-1]["payload"]["reason"] in ("sensitive_response", "second_layer_blocked")
            finally:
                session.stop("done")
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def testUserTranscriptVoiceStopAndContinueOverWs(self):
        from neurova.computer_use import desktop_pause
        from neurova.computer_use.realtime_providers import OpenAIRealtimeWSProvider
        from neurova.computer_use.realtime_session import RealtimeSession
        from neurova.computer_use.scoped_state import SessionScope

        server = _LocalRealtimeServer().start()
        try:
            provider = OpenAIRealtimeWSProvider(
                baseUrl=f"http://127.0.0.1:{server.port}/v1",
                model="gpt-live-1", apiKey="sk-test",
            )
            session = RealtimeSession(SessionScope("t1", "s-voice"), provider=provider)
            session.start()
            try:
                server.waitFor(lambda ev: ev.get("type") == "session.update")
                server.push({
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "暂停一下",
                })
                await _waitPump(session, provider, lambda: session.status()["state"] == "paused")
                assert session.status()["state"] == "paused"
                assert desktop_pause.checkPaused("t1", "s-voice") is True

                server.push({
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "繼續執行",
                })
                await _waitPump(session, provider, lambda: session.status()["state"] == "active")
                assert session.status()["state"] == "active"
                assert desktop_pause.checkPaused("t1", "s-voice") is False
                slo = session.slo().summary()
                assert slo["barge_in_stop_ms"]["count"] >= 1
            finally:
                session.stop("done")
        finally:
            server.stop()

    def testDisconnectAndServerErrorExposeHonestState(self):
        from neurova.computer_use.realtime_providers import OpenAIRealtimeWSProvider
        from neurova.computer_use.realtime_session import RealtimeSession
        from neurova.computer_use.scoped_state import SessionScope

        server = _LocalRealtimeServer(responder=lambda ev, conn, srv: (
            [{"type": "error", "status": 400, "code": "bad_model",
              "message": "Model does not support this protocol."}]
            if ev.get("type") == "session.update" else []
        )).start()
        try:
            provider = OpenAIRealtimeWSProvider(
                baseUrl=f"http://127.0.0.1:{server.port}/v1",
                model="gpt-live-1", apiKey="sk-test",
            )
            session = RealtimeSession(SessionScope("t1", "s-err"), provider=provider)
            session.start()
            try:
                deadline = time.monotonic() + 3.0
                while not provider.statsSnapshot().get("last_error") and time.monotonic() < deadline:
                    time.sleep(0.02)
                err = provider.statsSnapshot().get("last_error") or {}
                assert "bad_model" in json.dumps(err, ensure_ascii=False) or "ModelProtocolUnsupported" in json.dumps(err, ensure_ascii=False)
            finally:
                session.stop("done")
            assert provider.sendVideo(_frame()) is False
            assert provider.statsSnapshot()["connected"] is False
        finally:
            server.stop()

    def testResolveProviderConfigFindsOpenCodeLiveAndEnvOverride(self, monkeypatch):
        from neurova.computer_use import realtime_providers as rp

        class _Prov:
            id = "opencode"
            api_key = "oc_sk_test_key"
            base_url = "https://opencode.ai/zen/v1"
            model_metadata = {
                "gpt-live-1": {
                    "id": "gpt-live-1",
                    "capabilities": ["text", "tool_use"],
                    "metadata": {
                        "type": "realtime",
                        "recommended_api": "live",
                        "api": {"live": {
                            "base_url": "https://opencode.ai/inference/openai/v1",
                            "capabilities": {"tools": {"supported": True}},
                        }},
                    },
                },
            }
            models = ["gpt-live-1"]
            default_model = "gpt-live-1"

        class _PM:
            def list_providers(self, *a, **k):
                return [_Prov()]

            def get_provider(self, pid):
                return _Prov() if pid == "opencode" else None

        monkeypatch.setattr(rp, "_getProviderManager", lambda: _PM())
        cfg = rp.resolveRealtimeProviderConfig()
        assert cfg["found"] is True
        assert cfg["provider"] == "opencode"
        assert cfg["model"] == "gpt-live-1"
        assert cfg["protocol"] == "openai-live"
        assert cfg["transport"] == "webrtc"
        assert cfg["live_base_url"] == "https://opencode.ai/inference/openai/v1"
        assert cfg["has_api_key"] is True
        assert "oc_sk_test_key" not in json.dumps({
            k: v for k, v in cfg.items() if k != "api_key"
        })

        monkeypatch.setenv("NEUROVA_REALTIME_WS_URL", "ws://127.0.0.1:9999/realtime?model=m1")
        monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "m1")
        envCfg = rp.resolveRealtimeProviderConfig()
        assert envCfg["found"] is True and envCfg["transport"] == "websocket"
        assert envCfg["ws_url"].startswith("ws://127.0.0.1:9999/")

    def testEnvBaseCreatesWebSocketProviderAndWebRtcRefusedHonestly(self, monkeypatch):
        from neurova.computer_use import realtime_providers as rp

        monkeypatch.setenv("NEUROVA_REALTIME_BASE_URL", "http://127.0.0.1:8888/v1")
        monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "gpt-realtime-test")
        monkeypatch.setenv("NEUROVA_REALTIME_API_KEY", "sk-env-key")
        cfg = rp.resolveRealtimeProviderConfig()
        assert cfg["found"] is True and cfg["transport"] == "websocket"
        assert cfg["ws_url"] == "ws://127.0.0.1:8888/v1/realtime?model=gpt-realtime-test"
        provider, meta = rp.createRealtimeProvider(cfg)
        assert provider is not None and meta["ok"] is True
        assert isinstance(provider, rp.OpenAIRealtimeWSProvider)
        assert "sk-env-key" not in json.dumps(meta, ensure_ascii=False)

        # WebRTC-only 真实模型（opencode openai-live）如实拒绝，不伪连接
        refused, meta2 = rp.createRealtimeProvider({
            "found": True, "transport": "webrtc", "protocol": "openai-live",
            "provider": "opencode", "model": "gpt-live-1",
            "live_base_url": "https://opencode.ai/inference/openai/v1",
            "api_key": "oc_sk_hidden", "has_api_key": True,
        })
        assert refused is None
        assert meta2["ok"] is False and meta2["reason"] == "webrtc_transport_not_implemented"
        assert "oc_sk_hidden" not in json.dumps(meta2, ensure_ascii=False)


async def _waitPump(session, provider, predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    merged = {"actions": [], "overlay": None, "speech": []}
    last = {"actions": [], "overlay": None, "speech": []}
    while time.monotonic() < deadline:
        last = await session.step()
        if isinstance(last, dict):
            if last.get("actions"):
                merged["actions"].extend(last.get("actions") or [])
            if last.get("overlay") is not None:
                merged["overlay"] = last.get("overlay")
            if last.get("speech"):
                merged["speech"].extend(last.get("speech") or [])
        if predicate():
            return merged
        await asyncio.sleep(0.02)
    raise AssertionError(f"等待 provider 泵送结果超时: {last}")


class TestProviderLiveness:
    @pytest.mark.asyncio
    async def testDisconnectReportsNotAliveAndFailsSession(self):
        """服务端断开：provider 存活度如实为否，会话经存活度检查转 failed（不空转）。"""
        from neurova.computer_use.realtime_providers import OpenAIRealtimeWSProvider
        from neurova.computer_use.realtime_session import RealtimeSession
        from neurova.computer_use.scoped_state import SessionScope

        server = _LocalRealtimeServer().start()
        try:
            provider = OpenAIRealtimeWSProvider(
                baseUrl=f"http://127.0.0.1:{server.port}/v1",
                model="gpt-live-1",
                apiKey="sk-test-secret",
            )
            session = RealtimeSession(SessionScope("t1", "s-live"), provider=provider)
            session.start()
            server.waitFor(lambda ev: ev.get("type") == "session.update")
            assert provider.liveness() == {"alive": True, "reason": ""}
            server.stop()  # 服务端断开
            deadline = time.monotonic() + 3.0
            while provider.liveness()["alive"] and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            live = provider.liveness()
            assert live["alive"] is False and live["reason"] == "connection_lost"
            await session.step()
            assert session.state() == "failed"
            assert "provider_disconnected" in session.status()["reason"]
            assert "sk-test-secret" not in json.dumps(session.status(), ensure_ascii=False)
            session.stop("done")
        finally:
            server.stop()
