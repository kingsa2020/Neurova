# -*- coding: utf-8 -*-
"""多渠道原生语音气泡出站契约。

覆盖（官方协议已核实）：
- Telegram：sendVoice multipart（OGG/OPUS，duration 秒）
- Discord：IS_VOICE_MESSAGE(1<<13) + attachments(duration_secs/waveform) + multipart files[0]
- QQ 官方 WS：富媒体上传 file_type=3（file_data base64）→ msg_type=7 media.file_info
- QQ OneBot：CQ:record（经既有 upload_file）
- 企业微信：AMR 转码（libopencore_amrnb）→ media/upload type=voice → msgtype=voice
"""

import asyncio
import base64
import json
import pathlib
import time
import wave

import pytest

from neurova.channels.voice_egress import VOICE_OUT_VOICE_BUBBLE


def _makeWav(path: pathlib.Path, seconds: float = 0.2) -> pathlib.Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return path


class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


# ── Telegram ──────────────────────────────────────────────────────────


class TestTelegramVoiceBubble:
    def _adapter(self):
        from neurova.channels.telegram_adapter import TelegramAdapter

        a = TelegramAdapter()
        a.bot_token = "tok"
        a._initialized = True
        a._ensure_initialized = lambda: True
        return a

    def test_voiceOutModeIsVoiceBubble(self):
        assert self._adapter().voiceOutMode == VOICE_OUT_VOICE_BUBBLE

    @pytest.mark.asyncio
    async def test_sendsVoiceViaMultipartSendVoice(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        captured = {}

        def fakeEncode(inPath, outPath, timeout=60, **kw):
            captured["in"] = str(inPath)
            captured["out"] = str(outPath)
            pathlib.Path(outPath).write_bytes(b"OggS-tg-voice")
            return True, "", 1200

        def fakePost(url, **kwargs):
            captured["url"] = url
            fileName, voiceFile, mime = kwargs["files"]["voice"]
            captured["voiceFileObj"] = voiceFile
            captured["voiceFileName"] = fileName
            captured["voiceMime"] = mime
            captured["voiceBytes"] = voiceFile.read() if hasattr(voiceFile, "read") else voiceFile
            captured.update({k: v for k, v in kwargs.items() if k != "files"})
            return _Resp(200, {"ok": True, "result": {"message_id": 778}})

        monkeypatch.setattr("neurova.core.ffmpeg.encodeVoiceOpus", fakeEncode, raising=False)
        import neurova.channels.telegram_adapter as tg

        monkeypatch.setattr(tg.requests, "post", fakePost)

        mid = await a.send_message("123", "", "voice", file_path=str(wav))

        assert mid == "778"
        assert captured["url"] == "https://api.telegram.org/bottok/sendVoice"
        assert captured["data"]["chat_id"] == "123"
        assert captured["data"]["duration"] == "1"
        assert captured["voiceFileName"].endswith(".ogg") and captured["voiceMime"].startswith("audio/")
        assert captured["voiceBytes"] == b"OggS-tg-voice"
        assert not isinstance(captured["voiceFileObj"], (bytes, bytearray)), (
            "语音上传不得整文件读成 bytes 进内存，应传文件对象由 requests 流式读取"
        )
        assert hasattr(captured["voiceFileObj"], "read")
        assert not pathlib.Path(captured["out"]).exists(), "临时 opus 文件未清理"

    @pytest.mark.asyncio
    async def test_transcodeFailureReturnsNoneAndSendsNothing(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []
        monkeypatch.setattr(
            "neurova.core.ffmpeg.encodeVoiceOpus",
            lambda *x, **k: (False, "boom", 0),
            raising=False,
        )
        import neurova.channels.telegram_adapter as tg

        monkeypatch.setattr(tg.requests, "post", lambda *x, **k: calls.append(1))
        assert await a.send_message("123", "", "voice", file_path=str(wav)) is None
        assert calls == []


# ── Discord ───────────────────────────────────────────────────────────


class TestDiscordVoiceBubble:
    def _adapter(self):
        from neurova.channels.discord import DiscordAdapter

        a = DiscordAdapter()
        a.bot_token = "tok"
        a._initialized = True
        return a

    def test_voiceOutModeIsVoiceBubble(self):
        assert self._adapter().voiceOutMode == VOICE_OUT_VOICE_BUBBLE

    @pytest.mark.asyncio
    async def test_sendsVoiceMessageMultipartWithWaveformAndFlags(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        captured = {}

        def fakeEncode(inPath, outPath, timeout=60, **kw):
            captured["encodeKw"] = kw
            pathlib.Path(outPath).write_bytes(b"OggS-dc-voice")
            return True, "", 1500

        def fakePost(url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return _Resp(200, {"id": "dc-1"})

        monkeypatch.setattr("neurova.core.ffmpeg.encodeVoiceOpus", fakeEncode, raising=False)
        monkeypatch.setattr(
            "neurova.core.ffmpeg.audioWaveform",
            lambda path, maxPoints=256, timeout=60: b"\x01\x02",
            raising=False,
        )
        import neurova.channels.discord as dc

        monkeypatch.setattr(dc.requests, "post", fakePost)

        mid = await a.send_message("chan-1", "", "voice", file_path=str(wav))

        assert mid == "dc-1"
        assert captured["url"].endswith("/channels/chan-1/messages")
        assert captured["headers"]["Authorization"] == "Bot tok"
        payload = json.loads(captured["data"]["payload_json"])
        assert payload["flags"] == (1 << 13)
        attachment = payload["attachments"][0]
        assert attachment["id"] == 0
        assert attachment["duration_secs"] == pytest.approx(1.5)
        assert base64.b64decode(attachment["waveform"]) == b"\x01\x02"
        fileName, fileBytes, mime = captured["files"]["files[0]"]
        assert fileName.endswith(".ogg") and mime == "audio/ogg"
        assert fileBytes == b"OggS-dc-voice"

    @pytest.mark.asyncio
    async def test_transcodeFailureReturnsNone(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []

        monkeypatch.setattr(
            "neurova.core.ffmpeg.encodeVoiceOpus",
            lambda *x, **k: (False, "boom", 0),
            raising=False,
        )
        import neurova.channels.discord as dc

        monkeypatch.setattr(dc.requests, "post", lambda *x, **k: calls.append(1))
        assert await a.send_message("chan-1", "", "voice", file_path=str(wav)) is None
        assert calls == []


# ── QQ 官方 WS ────────────────────────────────────────────────────────


class TestQQOfficialVoiceBubble:
    def _adapter(self):
        from neurova.channels import qq_ws
        from neurova.channels.base import ChannelConfig

        a = qq_ws.QQWebSocketAdapter(
            ChannelConfig(channel_type="qq", enabled=True, app_id="app-1",
                          app_secret="cs-1", extra={})
        )
        a.access_token = "tok"
        a.token_expire_time = float("inf")
        a._last_msg_id["openid-1"] = "MSG1"
        a._last_msg_id["oc_group"] = "G1"
        return a

    def test_voiceOutModeIsVoiceBubble(self):
        assert self._adapter().voiceOutMode == VOICE_OUT_VOICE_BUBBLE

    @pytest.mark.asyncio
    async def test_uploadsVoiceThenSendsMsgType7Media(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []

        def fakeEncode(inPath, outPath, timeout=60, **kw):
            pathlib.Path(outPath).write_bytes(b"OggS-qq-voice")
            return True, "", 900

        def fakePost(url, json=None, headers=None, timeout=None):
            calls.append({"url": url, "json": json, "headers": headers})
            if url.endswith("/files"):
                return _Resp(200, {"file_uuid": "u1", "file_info": "FI123", "ttl": 300})
            return _Resp(200, {"id": "qq-voice-1"})

        monkeypatch.setattr("neurova.core.ffmpeg.encodeVoiceOpus", fakeEncode, raising=False)
        import neurova.channels.qq_ws as qw

        monkeypatch.setattr(qw.requests, "post", fakePost)

        mid = await a.send_message("openid-1", "", "voice", file_path=str(wav), qq_message_type="c2c")

        assert mid == "qq-voice-1"
        assert len(calls) == 2
        up, msg = calls
        assert up["url"].endswith("/v2/users/openid-1/files")
        assert up["json"]["file_type"] == 3
        assert up["json"]["file_name"].endswith(".ogg")
        assert base64.b64decode(up["json"]["file_data"]) == b"OggS-qq-voice"
        assert up["json"]["srv_send_msg"] is False
        assert up["headers"]["Authorization"] == "QQBot tok"
        assert msg["url"].endswith("/v2/users/openid-1/messages")
        assert msg["json"]["msg_type"] == 7
        assert msg["json"]["media"] == {"file_info": "FI123"}
        assert msg["json"]["msg_id"] == "MSG1" and msg["json"]["msg_seq"] == 1

    @pytest.mark.asyncio
    async def test_groupUsesGroupUploadAndMessageEndpoints(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []

        def fakeEncode(inPath, outPath, timeout=60, **kw):
            pathlib.Path(outPath).write_bytes(b"OggS-q")
            return True, "", 800

        monkeypatch.setattr("neurova.core.ffmpeg.encodeVoiceOpus", fakeEncode, raising=False)

        def fakePost(url, json=None, headers=None, timeout=None):
            calls.append(url)
            if url.endswith("/files"):
                return _Resp(200, {"file_info": "FIG"})
            return _Resp(200, {"id": "qq-g-1"})

        import neurova.channels.qq_ws as qw

        monkeypatch.setattr(qw.requests, "post", fakePost)
        mid = await a.send_message("oc_group", "", "voice", file_path=str(wav), qq_message_type="group")
        assert mid == "qq-g-1"
        assert calls[0].endswith("/v2/groups/oc_group/files")
        assert calls[1].endswith("/v2/groups/oc_group/messages")

    @pytest.mark.asyncio
    async def test_without_msgIdIsHonestNone(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []
        import neurova.channels.qq_ws as qw

        monkeypatch.setattr(qw.requests, "post", lambda *x, **k: calls.append(1))
        assert await a.send_message("openid-x", "", "voice", file_path=str(wav)) is None
        assert calls == []

    @pytest.mark.asyncio
    async def test_transcodeFailureSendsNothing(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []
        monkeypatch.setattr(
            "neurova.core.ffmpeg.encodeVoiceOpus",
            lambda *x, **k: (False, "boom", 0),
            raising=False,
        )
        import neurova.channels.qq_ws as qw

        monkeypatch.setattr(qw.requests, "post", lambda *x, **k: calls.append(1))
        assert await a.send_message("openid-1", "", "voice", file_path=str(wav)) is None
        assert calls == []


# ── QQ OneBot (qqbot) ─────────────────────────────────────────────────


class TestQQBotVoiceBubble:
    def _adapter(self):
        from neurova.channels.qqbot import QQBotAdapter

        a = QQBotAdapter()
        a.access_token = "tok"
        a.http_api_url = "http://127.0.0.1:3000"
        a._initialized = True
        return a

    def test_voiceOutModeIsVoiceBubble(self):
        assert self._adapter().voiceOutMode == VOICE_OUT_VOICE_BUBBLE

    @pytest.mark.asyncio
    async def test_voiceUsesCQRecordViaUpload(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []
        import neurova.channels.qqbot as qb

        def fakePost(url, **kwargs):
            calls.append(("upload", url, kwargs))
            return _Resp(200, {"retcode": 0, "data": {"file_id": "fid1"}})

        def fakeRequest(method, url, **kwargs):
            calls.append(("api", url, kwargs))
            return _Resp(200, {"retcode": 0, "data": {"message_id": 321}})

        monkeypatch.setattr(qb.requests, "post", fakePost)
        monkeypatch.setattr(qb.requests, "request", fakeRequest)
        mid = await a.send_message("u-openid-1", "", "voice", file_path=str(wav))

        assert mid
        assert calls[0][1].endswith("/upload_file")
        assert calls[1][1].endswith("/send_private_msg")
        assert "[CQ:record,file=fid1]" in calls[1][2]["json"]["message"]

    @pytest.mark.asyncio
    async def test_missingFileReturnsNone(self, tmp_path):
        a = self._adapter()
        assert await a.send_message("u-openid-1", "", "voice", file_path=str(tmp_path / "absent.wav")) is None


# ── 企业微信 ──────────────────────────────────────────────────────────


class TestWeComVoiceBubble:
    def _adapter(self):
        from neurova.channels.base import ChannelConfig
        from neurova.channels.wecom import WeComAdapter

        a = WeComAdapter(
            ChannelConfig(
                channel_type="wecom",
                app_id="corp",
                app_secret="sec",
                webhook_token="t",
                extra={"encoding_aes_key": "a" * 43, "corpid": "corp", "agentid": "1000002"},
            )
        )
        a._access_token = "tok"
        a._token_expires_at = time.time() + 3600
        return a

    def test_voiceOutModeIsVoiceBubble(self):
        assert self._adapter().voiceOutMode == VOICE_OUT_VOICE_BUBBLE

    @pytest.mark.asyncio
    async def test_encodesAmrUploadsThenSendsVoiceMessage(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        captured = {}

        def fakeAmr(inPath, outPath, timeout=60):
            captured["amrOut"] = str(outPath)
            pathlib.Path(outPath).write_bytes(b"#!AMR\nfake")
            return True, "", 1500

        async def fakeMedia(url, filePath):
            captured["uploadUrl"] = url
            captured["uploadPath"] = filePath
            captured["uploadBytes"] = pathlib.Path(filePath).read_bytes()
            return {"errcode": 0, "media_id": "MEDIA1"}

        async def fakePostJson(url, payload):
            captured["sendUrl"] = url
            captured["payload"] = payload
            return {"errcode": 0, "msgid": 99}

        monkeypatch.setattr("neurova.core.ffmpeg.encodeVoiceAmr", fakeAmr, raising=False)
        monkeypatch.setattr(a, "_postMedia", fakeMedia)
        monkeypatch.setattr(a, "_postJson", fakePostJson)

        mid = await a.send_message("u1", "", "voice", file_path=str(wav))

        assert mid == "99"
        assert "type=voice" in captured["uploadUrl"] and "access_token=tok" in captured["uploadUrl"]
        assert captured["uploadBytes"] == b"#!AMR\nfake"
        payload = captured["payload"]
        assert payload["msgtype"] == "voice"
        assert payload["voice"] == {"media_id": "MEDIA1"}
        assert payload["touser"] == "u1"
        assert payload["agentid"] == 1000002
        assert not pathlib.Path(captured["amrOut"]).exists(), "临时 amr 文件未清理"

    @pytest.mark.asyncio
    async def test_over60SecondsIsRejectedHonestly(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []

        def fakeAmr(inPath, outPath, **k):
            pathlib.Path(outPath).write_bytes(b"#!AMR\n")
            return True, "", 61000

        monkeypatch.setattr("neurova.core.ffmpeg.encodeVoiceAmr", fakeAmr, raising=False)

        async def fakeMedia(url, filePath):
            calls.append("upload")
            return {"errcode": 0, "media_id": "M"}

        async def fakePostJson(url, payload):
            calls.append("send")
            return {"errcode": 0, "msgid": 1}

        monkeypatch.setattr(a, "_postMedia", fakeMedia)
        monkeypatch.setattr(a, "_postJson", fakePostJson)
        assert await a.send_message("u1", "", "voice", file_path=str(wav)) is None
        assert calls == []

    @pytest.mark.asyncio
    async def test_transcodeFailureReturnsNone(self, tmp_path, monkeypatch):
        wav = _makeWav(tmp_path / "tts.wav")
        a = self._adapter()
        calls = []
        monkeypatch.setattr(
            "neurova.core.ffmpeg.encodeVoiceAmr",
            lambda *x, **k: (False, "boom", 0),
            raising=False,
        )

        async def fakeMedia(url, filePath):
            calls.append("upload")
            return {"errcode": 0, "media_id": "M"}

        monkeypatch.setattr(a, "_postMedia", fakeMedia)
        assert await a.send_message("u1", "", "voice", file_path=str(wav)) is None
        assert calls == []
