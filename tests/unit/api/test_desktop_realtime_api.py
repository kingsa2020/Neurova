# -*- coding: utf-8 -*-
"""实时会话（Realtime Lane）REST 入面：/computer/desktop/realtime/*。

红灯锚点（实现前应失败）：路由不存在（404）——R0/R1 切片的实时运行时只能由脚本构造，
生产上没有入口能启动/停止它；前端面板无从而非靠脚本使用实时会话。

验收：
- 五端点 start/stop/status/text/review 均走属主本人或 admin（非属主 403、未知会话 404）；
- 诚实失败：连续帧/实时通道关闭 → 403 unsupported_method 点名原因；provider 不可创建
  （WebRTC-only 未实现/未配置）→ 409 realtime_provider_unavailable 点名原因，不伪启动；
- 全链：本地 OpenAI Realtime-compatible WS 服务 + 真 HTTP 端点 → 运行时登记、泵送在跑、
  会话事件以 computer_action 帧（tool=realtime）广播给前端既有订阅；
- 响应面不含 API 密钥。
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.unit.computer_use.test_realtime_provider_ws import _LocalRealtimeServer


def _lane(available=True, reason="realtime_protocol_ready"):
    return {
        "available": available,
        "mode": "realtime_stream" if available else "fallback",
        "reason": "realtime_protocol_ready" if available else reason,
        "fallback": "" if available else "fast_slow",
        "model": "rt-model",
        "realtime": available,
        "stream_enabled": available,
        "voice_available": True,
        "max_fps": 30.0,
        "max_frame_edge": 1280,
    }


class _FakeSyncManager:
    def __init__(self):
        self.payloads = []

    def register_or_create_session(self, **kwargs):
        return None

    async def broadcast_event(self, session_id, event):
        self.payloads.append(dict(event.payload))


@pytest.fixture
def client(monkeypatch):
    """装置：自建 FastAPI 挂 computer 路由，身份可切换；持久 TestClient（同一事件循环，
    否则后台泵送任务会随请求级临时循环一起销毁）。"""
    from neurova.api.endpoints import computer as computer_api
    from neurova.session_manager import get_session_manager
    from neurova.computer_use import desktop_pause, native_hud, realtime_host, realtime_windows
    from neurova.computer_use import user_activity
    from neurova.core import cancel_token
    from neurova.sync import session_sync_manager as ssm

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
    fakeSync = _FakeSyncManager()
    monkeypatch.setattr(ssm, "get_session_sync_manager", lambda: fakeSync)
    monkeypatch.setattr("neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad")
    monkeypatch.delenv("NEUROVA_CU_POLICY_JSON", raising=False)
    monkeypatch.delenv("NEUROVA_CU_HIT_TEST", raising=False)
    for name in ("NEUROVA_REALTIME_WS_URL", "NEUROVA_REALTIME_BASE_URL",
                 "NEUROVA_REALTIME_MODEL", "NEUROVA_REALTIME_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_windows.resetRuntimesForTest()
    realtime_host.resetRealtimeHostForTest()
    native_hud.resetNativeHudForTest()
    with TestClient(app) as tc:
        yield tc, holder, fakeSync
    realtime_host.resetRealtimeHostForTest()
    realtime_windows.resetRuntimesForTest()
    native_hud.resetNativeHudForTest()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()


def _responder(event, conn, server):
    """脚本化服务端：会话更新回 session.created；用户文本回一句语音文本收尾。"""
    etype = event.get("type")
    if etype == "session.update":
        return [{"type": "session.created", "session": {"id": "local-sess"}}]
    if etype == "conversation.item.create":
        item = event.get("item") or {}
        if item.get("type") == "message":
            return [
                {"type": "response.output_text.delta", "response_id": "r1", "delta": "已收到"},
                {"type": "response.done", "response": {"id": "r1"}},
            ]
    return None


def _waitPayload(fakeSync, predicate, timeout=5.0, what="广播帧"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = [p for p in fakeSync.payloads if predicate(p)]
        if found:
            return found
        time.sleep(0.02)
    raise AssertionError(f"等待超时：{what}；已见: {fakeSync.payloads[-5:]}")


class TestRealtimeAccessControl:
    def test_non_owner_404_unknown_session(self, client):
        tc, holder, _ = client
        holder["user"] = {"user_id": "mallory", "role": "user"}
        resp = tc.post("/api/v1/computer/desktop/realtime/start", json={"session_id": "sess-b2"})
        assert resp.status_code == 403, resp.text
        holder["user"] = {"user_id": "alice", "role": "user"}
        for method, path in (
            ("post", "/api/v1/computer/desktop/realtime/start"),
            ("post", "/api/v1/computer/desktop/realtime/stop"),
            ("post", "/api/v1/computer/desktop/realtime/text"),
            ("post", "/api/v1/computer/desktop/realtime/review"),
        ):
            body = {"session_id": "nope", "text": "x", "review_id": "r"}
            assert getattr(tc, method)(path, json=body).status_code == 404, (path, method)
        assert tc.get("/api/v1/computer/desktop/realtime/status",
                      params={"session_id": "nope"}).status_code == 404

    def test_admin_can_start_for_other_session(self, client, monkeypatch):
        """admin 可替他人会话启动（与 /desktop/* 家族同规）。"""
        from neurova.computer_use import realtime_host as rh

        tc, holder, _ = client
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane(False, "stream_disabled"))
        holder["user"] = {"user_id": "root", "role": "admin"}
        resp = tc.post("/api/v1/computer/desktop/realtime/start",
                       json={"session_id": "sess-b2", "enable_audio": False, "enable_frames": False})
        # 过了归属校验；因音视频全关被 400 拒（而非 403/404）
        assert resp.status_code == 400, resp.text


class TestRealtimeHonestFailures:
    def test_stream_disabled_403_names_reason(self, client, monkeypatch):
        from neurova.computer_use import realtime_host as rh

        tc, _, _ = client
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane(False, "stream_disabled"))
        monkeypatch.setattr(rh, "resolveRealtimeProviderConfig", lambda **kw: {
            "found": True, "transport": "websocket", "protocol": "openai-realtime",
            "provider": "env", "model": "rt-model",
            "ws_url": "ws://127.0.0.1:9/realtime?model=rt-model", "api_key": "sk-hidden", "has_api_key": True,
        })
        resp = tc.post("/api/v1/computer/desktop/realtime/start",
                       json={"session_id": "sess-a1", "enable_audio": False})
        assert resp.status_code == 403, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "unsupported_method"
        assert detail["reason"] == "stream_disabled"
        assert "NEUROVA_CU_STREAM" in detail["message"]

    def test_provider_unavailable_409_names_reason(self, client, monkeypatch):
        from neurova.computer_use import realtime_host as rh

        tc, _, _ = client
        monkeypatch.setattr(rh, "resolveRealtimeProviderConfig", lambda **kw: {
            "found": True, "transport": "webrtc", "protocol": "openai-live",
            "provider": "opencode", "model": "gpt-live-1",
            "live_base_url": "https://example.invalid/v1",
            "api_key": "oc_secret_hidden", "has_api_key": True,
        })
        resp = tc.post("/api/v1/computer/desktop/realtime/start",
                       json={"session_id": "sess-a1", "enable_audio": False})
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "realtime_provider_unavailable"
        assert detail["reason"] == "webrtc_transport_not_implemented"
        assert "oc_secret_hidden" not in resp.text

    def test_no_media_requested_400(self, client):
        tc, _, _ = client
        resp = tc.post("/api/v1/computer/desktop/realtime/start",
                       json={"session_id": "sess-a1", "enable_audio": False, "enable_frames": False})
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"]["code"] == "missing_params"

    def test_text_without_runtime_404_and_empty_400(self, client):
        tc, _, _ = client
        resp = tc.post("/api/v1/computer/desktop/realtime/text",
                       json={"session_id": "sess-a1", "text": "你好"})
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"]["code"] == "realtime_not_active"


class TestRealtimeFullChain:
    def test_start_status_text_review_stop_over_http(self, client, monkeypatch):
        """真 HTTP 端点 → 宿主装配 → 本地 WS provider → 会话事件广播 → 停止回收。"""
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_windows as rw

        tc, _, fakeSync = client
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        server = _LocalRealtimeServer(responder=_responder).start()
        try:
            monkeypatch.setenv("NEUROVA_REALTIME_BASE_URL", f"http://127.0.0.1:{server.port}/v1")
            monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "gpt-live-1")
            monkeypatch.setenv("NEUROVA_REALTIME_API_KEY", "sk-test-secret")
            resp = tc.post("/api/v1/computer/desktop/realtime/start", json={
                "session_id": "sess-a1", "enable_audio": False, "enable_frames": False,
                "text": "打开记事本",
            })
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data["ok"] is True and data["already_active"] is False
            assert data["audio_enabled"] is False and data["frames_enabled"] is False
            assert data["status"]["session"]["state"] == "active"
            assert "sk-test-secret" not in resp.text
            from neurova.computer_use.scoped_state import SessionScope

            entry = rh.getRealtimeEntry(SessionScope("default", "sess-a1"))
            assert entry is not None and rw.getActiveRuntime("default", "sess-a1") is entry.runtime

            status = tc.get("/api/v1/computer/desktop/realtime/status",
                            params={"session_id": "sess-a1"}).json()["data"]
            assert status["active"] is True
            assert status["realtime"]["state"] == "active"

            # 启动文本经真 WS 协议送达本地服务；服务端回的语音文本以 computer_action 帧广播
            server.waitFor(lambda ev: ev.get("type") == "conversation.item.create")
            speech = _waitPayload(
                fakeSync, lambda p: p.get("tool") == "realtime" and p.get("kind") == "speech",
                what="speech 帧",
            )[0]
            assert speech["text"] == "已收到"
            kinds = {p.get("kind") for p in fakeSync.payloads if p.get("tool") == "realtime"}
            assert "status" in kinds and "frame_meta" not in kinds

            resp = tc.post("/api/v1/computer/desktop/realtime/text",
                           json={"session_id": "sess-a1", "text": "  "})
            assert resp.status_code == 400, resp.text
            resp = tc.post("/api/v1/computer/desktop/realtime/text",
                           json={"session_id": "sess-a1", "text": "输入 hello"})
            assert resp.status_code == 200, resp.text
            assert resp.json()["data"]["ok"] is True
            server.waitFor(
                lambda ev: ev.get("type") == "conversation.item.create"
                and len([e for e in server.events
                         if e.get("type") == "conversation.item.create"]) >= 2
            )
            assert len([ev for ev in server.events
                        if ev.get("type") == "conversation.item.create"]) >= 2

            # 评审：发送/永久删除类动作停在 review_required，属主经端点批准
            verdict = entry.runtime.session.safety.evaluatePreAction(
                "computer_type", {"text": "请发送这封邮件，然后永久删除附件"},
                tenantId="default", sessionKey="sess-a1",
            )
            assert verdict.review_required is True
            resp = tc.post("/api/v1/computer/desktop/realtime/review", json={
                "session_id": "sess-a1", "review_id": verdict.review_id,
            })
            assert resp.status_code == 200, resp.text
            assert resp.json()["data"]["approved"] is True
            assert resp.json()["data"]["approver"] == "alice"

            resp = tc.post("/api/v1/computer/desktop/realtime/stop",
                           json={"session_id": "sess-a1"})
            assert resp.status_code == 200, resp.text
            stopData = resp.json()["data"]
            assert stopData["stopped"] is True
            assert stopData["status"]["session"]["state"] == "stopped"
            status = tc.get("/api/v1/computer/desktop/realtime/status",
                            params={"session_id": "sess-a1"}).json()["data"]
            assert status["active"] is False and status["realtime"] is None
            again = tc.post("/api/v1/computer/desktop/realtime/stop",
                            json={"session_id": "sess-a1"}).json()["data"]
            assert again["stopped"] is False
            deadline = time.monotonic() + 3.0
            while not entry.pumpTask.done() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert entry.pumpTask.done()
            assert rw.getActiveRuntime("default", "sess-a1") is None
            assert "sk-test-secret" not in json.dumps(fakeSync.payloads, ensure_ascii=False)
        finally:
            server.stop()


class TestRealtimeOverlayBroadcastContract:
    def testOverlayFramesUseCanonicalPayloadOverlayWithMonotonicRevisionAndClear(
        self, client, monkeypatch, caplog,
    ):
        import logging

        from neurova.computer_use import realtime_host as rh
        from neurova.security import desktop_audit

        tc, _, fakeSync = client
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        server = _LocalRealtimeServer(responder=_responder).start()
        secret = "机密注记 SECRET-API-OVERLAY-7"
        try:
            monkeypatch.setenv("NEUROVA_REALTIME_BASE_URL", f"http://127.0.0.1:{server.port}/v1")
            monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "gpt-live-1")
            monkeypatch.setenv("NEUROVA_REALTIME_API_KEY", "sk-test-secret")
            with caplog.at_level(logging.DEBUG):
                resp = tc.post("/api/v1/computer/desktop/realtime/start", json={
                    "session_id": "sess-a1", "enable_audio": False, "enable_frames": False,
                    "text": "开始",
                })
                assert resp.status_code == 200, resp.text
                server.waitFor(lambda ev: ev.get("type") == "session.update")
                for command in (
                    {"action": "mark", "shape": "point", "coords": {"x": 1, "y": 2}, "label": "这里"},
                    {"action": "note", "note": {"text": secret, "x": 3, "y": 4, "color": "#ff0000", "ttlMs": 0}},
                    {"action": "clear", "scope": "all"},
                    {"action": "clear_all"},
                ):
                    server.push({"type": "computer.overlay", "command": command})
                _waitPayload(
                    fakeSync,
                    lambda p: p.get("tool") == "realtime" and p.get("kind") == "overlay"
                    and isinstance(p.get("overlay"), dict)
                    and p["overlay"].get("revision") == 4,
                    what="overlay rev4 帧",
                )
                overlayFrames = [
                    p for p in fakeSync.payloads
                    if p.get("tool") == "realtime" and p.get("kind") == "overlay"
                ]
                assert len(overlayFrames) >= 4
                states = [frame["overlay"] for frame in overlayFrames[:4]]
                assert [state["revision"] for state in states] == [1, 2, 3, 4]
                for state in states:
                    assert set(state) == {"marks", "notes", "summary", "revision", "coordinate_space"}
                    assert state["coordinate_space"] == "frame_px"
                assert states[0]["marks"][0]["shape"] == "point"
                assert states[1]["notes"][0]["text"] == secret
                assert states[1]["notes"][0]["color"] == "#ff0000"
                assert states[2]["marks"] == [] and states[2]["notes"] == [] and states[2]["summary"] == ""
                assert states[3]["marks"] == [] and states[3]["notes"] == []
                for frame in overlayFrames:
                    for key in ("marks", "notes", "revision", "coordinate_space"):
                        assert key not in frame, (key, frame)
                    assert secret not in str(frame.get("summary", ""))
                dumped = json.dumps(overlayFrames, ensure_ascii=False)
                assert "base64" not in dumped and "image/png" not in dumped
            store = desktop_audit.get_desktop_audit_store()
            rows = store.query_actions(tool="realtime_overlay", session="sess-a1")
            assert len(rows) >= 4
            auditDump = json.dumps(rows, ensure_ascii=False)
            assert secret not in auditDump
            assert secret not in caplog.text
            stop = tc.post("/api/v1/computer/desktop/realtime/stop", json={"session_id": "sess-a1"})
            assert stop.status_code == 200, stop.text
        finally:
            server.stop()


class TestRealtimeNativeHudApi:
    def testStatusExposesHudConfigLifecycleAndOverlayFeed(self, client, monkeypatch):
        """原生 HUD：默认关如实暴露；开启后经既有 overlay 帧单源喂 HUD，停止回收。"""
        from neurova.computer_use import native_hud as nh
        from neurova.computer_use import realtime_host as rh
        from tests.unit.computer_use.test_native_hud_r3 import _FakeHud

        tc, _, _ = client
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        off = tc.get("/api/v1/computer/desktop/realtime/status",
                     params={"session_id": "sess-a1"}).json()["data"]
        assert off["hud"]["enabled"] is False
        assert off["hud"]["running"] is False
        assert off["hud"]["reason"] == "disabled"

        monkeypatch.setenv(nh.HUD_ENV, "on")
        monkeypatch.setattr(nh, "_platformSupported", lambda: True)
        _FakeHud.instances = []
        monkeypatch.setattr(nh, "NativeOverlayHud", _FakeHud)
        server = _LocalRealtimeServer(responder=_responder).start()
        try:
            monkeypatch.setenv("NEUROVA_REALTIME_BASE_URL", f"http://127.0.0.1:{server.port}/v1")
            monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "gpt-live-1")
            monkeypatch.setenv("NEUROVA_REALTIME_API_KEY", "sk-test-secret")
            resp = tc.post("/api/v1/computer/desktop/realtime/start", json={
                "session_id": "sess-a1", "enable_audio": False, "enable_frames": False,
                "text": "开始",
            })
            assert resp.status_code == 200, resp.text
            assert "sk-test-secret" not in resp.text
            server.waitFor(lambda ev: ev.get("type") == "session.update")
            status = tc.get("/api/v1/computer/desktop/realtime/status",
                            params={"session_id": "sess-a1"}).json()["data"]
            assert status["hud"]["enabled"] is True
            assert status["hud"]["running"] is True
            assert status["hud"]["styles"]["click_through"] is True
            assert status["hud"]["display_affinity"]["excluded_from_capture"] is True

            server.push({"type": "computer.overlay", "command": {
                "action": "mark", "shape": "box", "coords": {"x": 1, "y": 2, "width": 3, "height": 4},
            }})
            server.push({"type": "computer.overlay", "command": {
                "action": "note", "note": {"text": "HUD 注记", "x": 5, "y": 6, "color": "#00ff00"},
            }})
            server.push({"type": "computer.overlay", "command": {"action": "clear_all"}})
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and len(_FakeHud.instances[0].applied) < 3:
                time.sleep(0.02)
            states = _FakeHud.instances[0].applied[:3]
            assert [s["revision"] for s in states] == [1, 2, 3]
            assert states[0]["marks"][0]["shape"] == "box"
            assert states[1]["notes"][0]["text"] == "HUD 注记"
            assert states[1]["notes"][0]["color"] == "#00ff00"
            assert states[2]["marks"] == [] and states[2]["notes"] == [] and states[2]["summary"] == ""
            status = tc.get("/api/v1/computer/desktop/realtime/status",
                            params={"session_id": "sess-a1"}).json()["data"]
            assert status["hud"]["state"]["revision"] == 3
            assert status["hud"]["state"]["notes"] == []

            stop = tc.post("/api/v1/computer/desktop/realtime/stop", json={"session_id": "sess-a1"})
            assert stop.status_code == 200, stop.text
            after = tc.get("/api/v1/computer/desktop/realtime/status",
                           params={"session_id": "sess-a1"}).json()["data"]
            assert after["active"] is False
            assert after["hud"]["running"] is False
            assert after["hud"]["reason"] == "stopped"
        finally:
            server.stop()
            nh.resetNativeHudForTest()


class TestRealtimeRecordingApi:
    def testRecordingStateStatusAndAuditOverHttp(self, client, monkeypatch, tmp_path):
        """显式录制开启：状态读面如实（mode/path/retention/active），停止后审计摘要可查。"""
        from neurova.computer_use import realtime_host as rh
        from neurova.security import desktop_audit

        tc, _, _ = client
        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
        recordDir = tmp_path / "rec-api"
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD", "on")
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_DIR", str(recordDir))
        monkeypatch.setattr(desktop_audit, "_DEFAULT_DB", str(tmp_path / "audit.db"))
        desktop_audit.reset_desktop_audit_store()
        server = _LocalRealtimeServer(responder=_responder).start()
        try:
            monkeypatch.setenv("NEUROVA_REALTIME_WS_URL", f"ws://127.0.0.1:{server.port}/realtime")
            monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "fake-rt")
            monkeypatch.setenv("NEUROVA_REALTIME_API_KEY", "sk-test-secret")
            resp = tc.post("/api/v1/computer/desktop/realtime/start", json={
                "session_id": "sess-a1", "enable_audio": False, "enable_frames": False,
                "text": "开始录制状态验证",
            })
            assert resp.status_code == 200, resp.text
            assert "sk-test-secret" not in resp.text
            data = resp.json()["data"]
            rec = data["status"]["media_policy"]["recording"]
            assert data["status"]["media_policy"]["mode"] == "local_recording"
            assert rec["active"] is True and rec["path"] == str(recordDir)
            assert rec["retention_hours"] == 24.0
            assert rec["max_bytes"] == 64 * 1024 * 1024
            assert data["provider_network"]["egress"] == "loopback"
            status = tc.get(
                "/api/v1/computer/desktop/realtime/status",
                params={"session_id": "sess-a1"},
            ).json()["data"]
            assert status["realtime"]["media_policy"]["recording"]["active"] is True
            assert status["realtime"]["provider_network"]["egress"] == "loopback"
            stop = tc.post(
                "/api/v1/computer/desktop/realtime/stop", json={"session_id": "sess-a1"},
            )
            assert stop.status_code == 200, stop.text
            rows = desktop_audit.get_desktop_audit_store().query_actions(
                tool="realtime_recording", session="sess-a1",
            )
            actions = sorted(json.loads(r["evidence"])["action"] for r in rows)
            assert actions == ["start", "stop"]
            for row in rows:
                assert "sk-test-secret" not in json.dumps(row, ensure_ascii=False)
            assert list(recordDir.glob("*/manifest.json"))
        finally:
            server.stop()
            desktop_audit.reset_desktop_audit_store()
