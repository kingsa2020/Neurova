# -*- coding: utf-8 -*-
"""R4 安全标记最小保留 + 本地/企业 provider 数据不出本机口径。

红灯锚点（实现前应失败）：
- 安全裁决审计行无 transcript / 屏幕文本摘要 / 动作记录的最小保留摘要块；
- `realtime_providers` 无 `NEUROVA_REALTIME_LOCAL_ONLY` / `NEUROVA_REALTIME_LOCAL_HOSTS`
  出站白名单策略，也无 `NEUROVA_REALTIME_PROVIDER=local-duplex` 本地进程内 provider 口径。
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest
from PIL import Image


def _jpeg(color=(10, 20, 30), size=(48, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=70)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    from neurova.computer_use import desktop_pause, realtime_windows
    from neurova.computer_use import screen_ocr
    from neurova.core import cancel_token
    from neurova.security import desktop_audit

    for name in (
        "NEUROVA_CU_POLICY_JSON", "NEUROVA_CU_HIT_TEST", "NEUROVA_CU_REALTIME_RECORD",
        "NEUROVA_CU_REALTIME_RECORD_DIR", "NEUROVA_CU_REALTIME_SCREEN_TEXT_OCR",
        "NEUROVA_REALTIME_LOCAL_ONLY", "NEUROVA_REALTIME_LOCAL_HOSTS",
        "NEUROVA_REALTIME_PROVIDER", "NEUROVA_REALTIME_WS_URL",
        "NEUROVA_REALTIME_BASE_URL", "NEUROVA_REALTIME_MODEL", "NEUROVA_REALTIME_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(desktop_audit, "_DEFAULT_DB", str(tmp_path / "audit.db"))
    desktop_audit.reset_desktop_audit_store()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_windows.resetRuntimesForTest()
    monkeypatch.setattr(
        "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad",
    )
    yield
    desktop_audit.reset_desktop_audit_store()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_windows.resetRuntimesForTest()


def _rows(tool: str, session: str):
    from neurova.security import desktop_audit

    return desktop_audit.get_desktop_audit_store().query_actions(
        tool=tool, session=session, limit=200,
    )


class TestSafetyMinimalRetention:
    @pytest.mark.asyncio
    async def testSafetyFlagRetainsDigestsOnly(self, monkeypatch, caplog):
        import logging

        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use import screen_ocr
        from neurova.computer_use.scoped_state import SessionScope

        secretUser = "请发送这封邮件 SECRET-USER-TRANSCRIPT-R4"
        secretVoice = "永久删除附件 SECRET-VOICE-R4"
        secretScreen = "屏幕密码 SECRET-SCREEN-TEXT-R4"
        secretAction = "发送给老板 SECRET-ACTION-TEXT-R4 永久删除附件"

        def _mustNotOcr(*args, **kwargs):
            raise AssertionError("已有 noteScreenText 时不应触发 OCR")

        monkeypatch.setattr(screen_ocr, "recognizeScreen", _mustNotOcr)

        async def dispatcher(tool, params):
            return {"success": True}

        session = rs.RealtimeSession(
            SessionScope("t1", "s-retain"), actionDispatcher=dispatcher, owner="alice",
        )
        session.start()
        session.submitText(secretUser)
        voice = await session.handleVoiceTranscript(secretVoice, final=True)
        assert voice["action"] == "none"
        summary = session.noteScreenText(secretScreen, source="ocr")
        assert summary["chars"] == len(secretScreen)
        assert summary["sha256"] == hashlib.sha256(secretScreen.encode("utf-8")).hexdigest()
        assert secretScreen not in json.dumps(summary, ensure_ascii=False)
        frameBytes = _jpeg()
        session.pushVideoFrame(rs.VideoFrame(
            seq=0, ts=0.0, width=48, height=32, mime="image/jpeg",
            payload=frameBytes, monitor="0",
        ))

        with caplog.at_level(logging.DEBUG):
            out = await session.dispatchAction("computer_type", {"text": secretAction})
        assert out["dispatched"] is False and out["code"] == "review_required"

        rows = _rows("realtime_safety", "s-retain")
        assert len(rows) == 1
        row = rows[0]
        evidence = json.loads(row["evidence"])
        retention = evidence["retention"]
        assert retention["policy"] == {
            "raw_text": False, "raw_pixels": False, "digest": "sha256",
        }
        transcript = retention["transcript"]
        assert transcript["turns"] == 2 and transcript["chars"] > 0
        assert len(transcript["sha256"]) == 64
        screenText = retention["screen_text"]
        assert screenText["available"] is True and screenText["source"] == "ocr"
        assert screenText["chars"] == len(secretScreen)
        assert screenText["sha256"] == hashlib.sha256(secretScreen.encode("utf-8")).hexdigest()
        screen = retention["screen"]
        assert screen["frame_seq"] == 1 and screen["width"] == 48 and screen["height"] == 32
        assert screen["bytes"] == len(frameBytes)
        assert screen["sha256"] == hashlib.sha256(frameBytes).hexdigest()
        action = retention["action"]
        assert action["kind"] == "action" and action["tool"] == "computer_type"
        assert action["params_keys"] == ["text"]
        assert len(action["params_sha256"]) == 64
        assert action["params_sha256"] == hashlib.sha256(
            json.dumps({"text": secretAction}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

        dumped = json.dumps(row, ensure_ascii=False)
        for secret in (secretUser, secretVoice, secretScreen, secretAction):
            assert secret not in dumped
        assert "SECRET-" not in dumped
        assert "base64" not in dumped
        dbDump = str(
            __import__("neurova.security.desktop_audit", fromlist=["x"])
            .get_desktop_audit_store()._conn.execute(
                "SELECT * FROM desktop_action_audit"
            ).fetchall()
        )
        assert "SECRET-" not in dbDump
        assert "SECRET-" not in caplog.text
        statusRetention = session.status()["retention"]
        assert statusRetention["transcript_turns"] == 2
        assert statusRetention["screen_text"]["sha256"] == screenText["sha256"]
        assert "SECRET-" not in json.dumps(statusRetention, ensure_ascii=False)
        session.stop("done")

    @pytest.mark.asyncio
    async def testBlockedVerdictAndEarlyReturnRetainDigests(self, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        monkeypatch.setenv("NEUROVA_CU_POLICY_JSON", json.dumps({"blocked_apps": ["Notepad"]}))
        secret = "SECRET-BLOCKED-TEXT-R4"

        async def dispatcher(tool, params):
            return {"success": True}

        session = rs.RealtimeSession(
            SessionScope("t1", "s-blocked"), actionDispatcher=dispatcher, owner="alice",
        )
        session.start()
        session.submitText(secret)
        out = await session.dispatchAction("computer_type", {"text": secret})
        assert out["dispatched"] is False and out["code"] == "policy_blocked"
        rows = _rows("realtime_safety", "s-blocked")
        assert len(rows) == 1
        evidence = json.loads(rows[0]["evidence"])
        assert evidence["verdict"] == "policy_blocked"
        retention = evidence["retention"]
        assert retention["transcript"]["turns"] == 1
        assert retention["transcript"]["sha256"]
        assert retention["action"]["tool"] == "computer_type"
        assert secret not in json.dumps(rows[0], ensure_ascii=False)

        # 暂停早退路径（blocked 但未进安全栈）也要有最小保留审计
        session.pause("test_pause")
        early = await session.dispatchAction("computer_type", {"text": "SECRET-PAUSED-R4"})
        assert early["dispatched"] is False and early["code"] == "desktop_paused"
        rows2 = _rows("realtime_safety", "s-blocked")
        assert len(rows2) == 2
        byVerdict = {json.loads(r["evidence"])["verdict"]: r for r in rows2}
        assert set(byVerdict) == {"policy_blocked", "desktop_paused"}
        pausedRow = byVerdict["desktop_paused"]
        pausedEvidence = json.loads(pausedRow["evidence"])
        assert pausedEvidence["verdict"] == "desktop_paused"
        assert pausedEvidence["retention"]["transcript"]["turns"] == 1
        assert pausedEvidence["retention"]["action"]["tool"] == "computer_type"
        assert "SECRET-PAUSED-R4" not in json.dumps(pausedRow, ensure_ascii=False)
        session.stop("done")

    @pytest.mark.asyncio
    async def testPreResponseFlagRetainsSpeechDigestNoSecret(self, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        secret = "sk-live-abcdef1234567890"
        speechText = f"我的密钥是 {secret}"
        session = rs.RealtimeSession(SessionScope("t1", "s-speech-retain"), owner="alice")
        session.start()
        session.submitText("请把配置发我 SECRET-USER-R4")
        out = await session.emitSpeechAsync(speechText)
        assert out["allowed"] is False and out["code"] == "sensitive_response"
        rows = _rows("realtime_safety", "s-speech-retain")
        assert len(rows) == 1
        row = rows[0]
        evidence = json.loads(row["evidence"])
        retention = evidence["retention"]
        assert retention["action"]["kind"] == "speech"
        assert retention["action"]["chars"] == len(speechText)
        assert retention["action"]["sha256"] == hashlib.sha256(
            speechText.encode("utf-8")
        ).hexdigest()
        assert retention["transcript"]["turns"] == 1
        dumped = json.dumps(row, ensure_ascii=False)
        assert secret not in dumped and "SECRET-USER-R4" not in dumped
        session.stop("done")

    @pytest.mark.asyncio
    async def testScreenTextOcrDigestAndFailureHonesty(self, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use import screen_ocr
        from neurova.computer_use.scoped_state import SessionScope

        ocrText = "Hello Screen SECRET-OCR-R4"
        calls = []

        def fakeOcr(pngBytes, engine=None):
            calls.append(len(pngBytes))
            return {
                "success": True, "engine": "fake-ocr",
                "blocks": [{"text": ocrText, "bbox": [0, 0, 10, 10], "confidence": 0.9}],
                "text": ocrText, "confidence": 0.9, "width": 48, "height": 32,
            }

        monkeypatch.setattr(screen_ocr, "recognizeScreen", fakeOcr)
        session = rs.RealtimeSession(SessionScope("t1", "s-ocr"), owner="alice")
        session.start()
        session.pushVideoFrame(rs.VideoFrame(
            seq=0, ts=0.0, width=48, height=32, mime="image/jpeg",
            payload=_jpeg(), monitor="0",
        ))
        out = await session.dispatchAction("computer_type", {"text": "请发送邮件"})
        assert out["code"] == "review_required"
        rows = _rows("realtime_safety", "s-ocr")
        retention = json.loads(rows[0]["evidence"])["retention"]
        screenText = retention["screen_text"]
        assert screenText["available"] is True
        assert screenText["source"] == "ocr_latest_frame"
        assert screenText["engine"] == "fake-ocr"
        assert screenText["blocks"] == 1
        assert screenText["chars"] == len(ocrText)
        assert screenText["sha256"] == hashlib.sha256(ocrText.encode("utf-8")).hexdigest()
        assert ocrText not in json.dumps(rows[0], ensure_ascii=False)
        assert len(calls) == 1
        session.stop("done")

        # OCR 失败诚实暴露原因
        def failingOcr(*args, **kwargs):
            raise screen_ocr.ScreenOcrError("ocr_unavailable", "no engine")

        monkeypatch.setattr(screen_ocr, "recognizeScreen", failingOcr)
        session2 = rs.RealtimeSession(SessionScope("t1", "s-ocr-fail"), owner="alice")
        session2.start()
        session2.pushVideoFrame(rs.VideoFrame(
            seq=0, ts=0.0, width=48, height=32, mime="image/jpeg",
            payload=_jpeg((1, 2, 3)), monitor="0",
        ))
        await session2.dispatchAction("computer_type", {"text": "请发送邮件"})
        rows2 = _rows("realtime_safety", "s-ocr-fail")
        retention2 = json.loads(rows2[0]["evidence"])["retention"]
        assert retention2["screen_text"]["available"] is False
        assert retention2["screen_text"]["reason"] == "ocr_unavailable"
        session2.stop("done")

        # 不可解码帧：不调用 OCR，如实报 frame_not_decodable
        called = []
        monkeypatch.setattr(screen_ocr, "recognizeScreen", lambda *a, **k: called.append(1))
        session3 = rs.RealtimeSession(SessionScope("t1", "s-ocr-bad"), owner="alice")
        session3.start()
        session3.pushVideoFrame(rs.VideoFrame(
            seq=0, ts=0.0, width=10, height=10, mime="image/jpeg",
            payload=b"\xff\xd8not-an-image", monitor="0",
        ))
        await session3.dispatchAction("computer_type", {"text": "请发送邮件"})
        rows3 = _rows("realtime_safety", "s-ocr-bad")
        retention3 = json.loads(rows3[0]["evidence"])["retention"]
        assert retention3["screen_text"]["available"] is False
        assert retention3["screen_text"]["reason"] == "frame_not_decodable"
        assert called == []
        session3.stop("done")

        # 显式关闭 OCR：不调用，reason=ocr_disabled
        monkeypatch.setenv("NEUROVA_CU_REALTIME_SCREEN_TEXT_OCR", "off")
        session4 = rs.RealtimeSession(SessionScope("t1", "s-ocr-off"), owner="alice")
        session4.start()
        session4.pushVideoFrame(rs.VideoFrame(
            seq=0, ts=0.0, width=48, height=32, mime="image/jpeg",
            payload=_jpeg((4, 5, 6)), monitor="0",
        ))
        await session4.dispatchAction("computer_type", {"text": "请发送邮件"})
        rows4 = _rows("realtime_safety", "s-ocr-off")
        retention4 = json.loads(rows4[0]["evidence"])["retention"]
        assert retention4["screen_text"]["available"] is False
        assert retention4["screen_text"]["reason"] == "ocr_disabled"
        session4.stop("done")


class TestLocalProviderNetworkPolicy:
    def testLocalOnlyPolicyHostClassificationAndAllowlist(self):
        from neurova.computer_use import realtime_providers as rp

        envOff = {}
        cases = {
            "ws://127.0.0.1:9000/realtime": ("loopback", True),
            "ws://localhost:9000/realtime": ("loopback", True),
            "ws://[::1]:9000/realtime": ("loopback", True),
            "ws://10.0.0.5:9000/realtime": ("private_network", True),
            "ws://172.16.0.1:9000/realtime": ("private_network", True),
            "ws://172.31.255.1:9000/realtime": ("private_network", True),
            "ws://192.168.1.9:9000/realtime": ("private_network", True),
            "ws://169.254.1.2:9000/realtime": ("link_local", True),
            "ws://[fd12::1]:9000/realtime": ("private_network", True),
            "ws://box.local:9000/realtime": ("local_name", True),
            "wss://api.openai.com/v1/realtime": ("external", False),
            "ws://8.8.8.8:9000/realtime": ("external", False),
            "ws://172.32.0.1:9000/realtime": ("external", False),
            "ws://198.51.100.10:9/realtime": ("external", False),
            "ws://192.0.2.10:9000/realtime": ("external", False),
            "ws://203.0.113.7:9000/realtime": ("external", False),
            "ws://198.18.0.1:9000/realtime": ("external", False),
            "ws://100.64.0.1:9000/realtime": ("external", False),
            "ws://[2001:db8::1]:9000/realtime": ("external", False),
        }
        for url, (egress, isLocal) in cases.items():
            res = rp.checkRealtimeEndpointAllowed(url, env=envOff)
            assert res["allowed"] is True, url
            assert res["egress"] == egress, (url, res)
            assert res["local"] is isLocal, (url, res)

        for url, reason in (
            ("ftp://127.0.0.1/x", "unsupported_scheme"),
            ("ws:///realtime", "missing_host"),
        ):
            res = rp.checkRealtimeEndpointAllowed(url, env=envOff)
            assert res["allowed"] is False and res["reason"] == reason, (url, res)

        envOn = {"NEUROVA_REALTIME_LOCAL_ONLY": "on"}
        assert rp.checkRealtimeEndpointAllowed("ws://127.0.0.1:9000/realtime", env=envOn)["allowed"] is True
        for url in (
            "wss://api.openai.com/v1/realtime",
            "ws://8.8.8.8:9000/realtime",
            "ws://172.32.0.1:9000/realtime",
            "ws://198.51.100.10:9/realtime",
            "ws://192.0.2.10:9000/realtime",
            "ws://203.0.113.7:9000/realtime",
            "ws://198.18.0.1:9000/realtime",
            "ws://[2001:db8::1]:9000/realtime",
            "ws://0.0.0.0:9000/realtime",
        ):
            res = rp.checkRealtimeEndpointAllowed(url, env=envOn)
            assert res["allowed"] is False, url
            assert res["reason"] == "realtime_local_only_blocked", (url, res)
            assert res["policy"]["local_only"] is True

        envAllow = {
            "NEUROVA_REALTIME_LOCAL_ONLY": "on",
            "NEUROVA_REALTIME_LOCAL_HOSTS": "realtime.corp.example, 10.9.0.0/16, 192.168.50.10, bad host!",
        }
        assert rp.checkRealtimeEndpointAllowed(
            "wss://realtime.corp.example/v1/realtime", env=envAllow
        )["allowed"] is True
        cidr = rp.checkRealtimeEndpointAllowed("ws://10.9.3.4:9000/realtime", env=envAllow)
        assert cidr["allowed"] is True and cidr["egress"] == "allowlisted"
        assert rp.checkRealtimeEndpointAllowed(
            "ws://192.168.50.10:9000/realtime", env=envAllow
        )["allowed"] is True
        assert rp.checkRealtimeEndpointAllowed(
            "ws://10.10.0.1:9000/realtime", env=envAllow
        )["allowed"] is True  # 内网地址本身在 local-only 允许范围
        assert rp.checkRealtimeEndpointAllowed(
            "wss://other.corp.example/v1/realtime", env=envAllow
        )["allowed"] is False
        policy = rp.localOnlyPolicy(env=envAllow)
        assert policy["local_only"] is True and policy["source"] == "env"
        assert "realtime.corp.example" in policy["allowed_hosts"]
        assert "10.9.0.0/16" in policy["allowed_hosts"]
        assert policy["invalid_hosts"]

    def testLocalOnlyPolicyInvalidEnvFailsClosed(self):
        from neurova.computer_use import realtime_providers as rp

        policy = rp.localOnlyPolicy(env={"NEUROVA_REALTIME_LOCAL_ONLY": "maybe"})
        assert policy["local_only"] is True
        assert policy["source"] == "env_invalid"
        assert "local_only" in policy["invalid"]
        res = rp.checkRealtimeEndpointAllowed(
            "wss://api.openai.com/v1/realtime",
            env={"NEUROVA_REALTIME_LOCAL_ONLY": "maybe"},
        )
        assert res["allowed"] is False and res["reason"] == "realtime_local_only_blocked"

        for raw in ("0", "false", "no", "off"):
            off = rp.localOnlyPolicy(env={"NEUROVA_REALTIME_LOCAL_ONLY": raw})
            assert off["local_only"] is False and off["source"] == "env"

        snap = rp.networkPolicySnapshot(env={
            "NEUROVA_REALTIME_LOCAL_ONLY": "on",
            "NEUROVA_REALTIME_LOCAL_HOSTS": "10.0.0.0/8",
        })
        assert snap["local_only"] is True and snap["allowed_hosts"] == ["10.0.0.0/8"]
        assert "api_key" not in json.dumps(snap, ensure_ascii=False)

    def testResolveAndCreateProviderEnforcesLocalOnly(self, monkeypatch):
        from neurova.computer_use import realtime_providers as rp

        secret = "sk-realtime-secret-r4"
        envExt = {
            rp.WS_URL_ENV: "wss://api.openai.com/v1/realtime",
            rp.WS_API_KEY_ENV: secret,
            "NEUROVA_REALTIME_LOCAL_ONLY": "on",
        }
        cfg = rp.resolveRealtimeProviderConfig(env=envExt)
        assert cfg["found"] is True
        assert cfg["network"]["allowed"] is False
        assert cfg["network"]["reason"] == "realtime_local_only_blocked"
        assert cfg["network"]["host"] == "api.openai.com"

        import websockets.sync.client as ws_sync

        def _mustNotConnect(*args, **kwargs):
            raise AssertionError("local-only 拒绝后不得发起连接")

        monkeypatch.setattr(ws_sync, "connect", _mustNotConnect)
        provider, meta = rp.createRealtimeProvider(cfg)
        assert provider is None
        assert meta["ok"] is False
        assert meta["reason"] == "realtime_local_only_blocked"
        assert meta["host"] == "api.openai.com"
        assert secret not in json.dumps(meta, ensure_ascii=False)

        envLocal = {
            rp.WS_URL_ENV: "ws://127.0.0.1:4321/realtime",
            rp.WS_MODEL_ENV: "local-model",
            "NEUROVA_REALTIME_LOCAL_ONLY": "on",
        }
        cfgLocal = rp.resolveRealtimeProviderConfig(env=envLocal)
        assert cfgLocal["network"]["allowed"] is True
        assert cfgLocal["network"]["egress"] == "loopback"
        provider2, meta2 = rp.createRealtimeProvider(cfgLocal)
        assert provider2 is not None
        assert meta2["ok"] is True and meta2["network"]["allowed"] is True
        assert meta2["network"]["egress"] == "loopback"
        assert "api_key" not in meta2
        assert provider2.network == meta2["network"]

        # 默认关时保持既有外部路由语义（不改变 provider 路由）
        cfgDefault = rp.resolveRealtimeProviderConfig(env={
            rp.WS_URL_ENV: "wss://api.openai.com/v1/realtime",
        })
        assert cfgDefault["network"]["allowed"] is True
        assert cfgDefault["network"]["local_only"] is False
        assert cfgDefault["network"]["egress"] == "external"
        provider3, meta3 = rp.createRealtimeProvider(cfgDefault)
        assert provider3 is not None and meta3["ok"] is True

    def testWsProviderConnectGuardBlocksExternalWhenLocalOnly(self, monkeypatch):
        from neurova.computer_use import realtime_providers as rp

        monkeypatch.setenv("NEUROVA_REALTIME_LOCAL_ONLY", "on")
        import websockets.sync.client as ws_sync

        def _mustNotConnect(*args, **kwargs):
            raise AssertionError("local-only 连接前守卫未生效")

        monkeypatch.setattr(ws_sync, "connect", _mustNotConnect)
        provider = rp.OpenAIRealtimeWSProvider(
            url="wss://api.openai.com/v1/realtime", model="m", apiKey="sk-hidden",
        )
        with pytest.raises(ConnectionError) as excInfo:
            provider.connect()
        assert "realtime_local_only_blocked" in str(excInfo.value)
        assert provider.connected is False
        assert provider.lastError.get("code") == "realtime_local_only_blocked"
        assert "sk-hidden" not in json.dumps(provider.lastError, ensure_ascii=False)

    def testLocalDuplexProviderEnvConfigAndNetworkMeta(self, monkeypatch):
        from neurova.computer_use import realtime_providers as rp
        from neurova.computer_use.realtime_session import LocalDuplexProvider

        cfg = rp.resolveRealtimeProviderConfig(env={
            "NEUROVA_REALTIME_PROVIDER": "local-duplex",
            "NEUROVA_REALTIME_LOCAL_ONLY": "on",
        })
        assert cfg["found"] is True
        assert cfg["provider"] == "local-duplex"
        assert cfg["transport"] == "in-process"
        assert cfg["network"]["allowed"] is True
        assert cfg["network"]["egress"] == "in_process"
        provider, meta = rp.createRealtimeProvider(cfg)
        assert isinstance(provider, LocalDuplexProvider)
        assert meta["ok"] is True and meta["transport"] == "in-process"
        assert meta["network"]["egress"] == "in_process"
        assert provider.network["egress"] == "in_process"
        assert provider.connect()["connected"] is True

        bad = rp.resolveRealtimeProviderConfig(env={
            "NEUROVA_REALTIME_PROVIDER": "unknown-provider",
        })
        assert bad["found"] is False
        assert bad["reason"].startswith("unsupported_realtime_provider")

    @pytest.mark.asyncio
    async def testSessionAndHostExposeProviderNetwork(self, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        provider = rs.LocalDuplexProvider()
        session = rs.RealtimeSession(
            SessionScope("t1", "s-net"), provider=provider, owner="alice",
        )
        session.start()
        assert session.status()["provider_network"]["egress"] == "in_process"
        session.stop("done")

        monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: {
            "available": True, "mode": "realtime_stream",
            "reason": "realtime_protocol_ready", "fallback": "",
            "model": "rt", "realtime": True, "stream_enabled": True,
            "voice_available": True, "max_fps": 10.0, "max_frame_edge": 960,
        })
        out = rh.startRealtimeForSession(
            SessionScope("t1", "s-net-host"),
            provider=rs.LocalDuplexProvider(), enableFrames=False, enableAudio=False,
            owner="alice",
        )
        assert out["ok"] is True
        assert out["provider_network"]["egress"] == "in_process"
        assert out["status"]["session"]["provider_network"]["egress"] == "in_process"
        rh.stopRealtimeForSession(SessionScope("t1", "s-net-host"), reason="done")
