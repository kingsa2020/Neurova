# -*- coding: utf-8 -*-
"""X-TTS-Engine / 引擎列表 / 状态三处 TTS 引擎标识必须同源且报真名。

事故：VoiceEngine 统一层路径下 `/audio/synthesize` 的 X-TTS-Engine 取
`get_info()["engine_class"]`（内层管理器类名 TTSManager），而直连 manager
降级路径取 `get_engine_name()`（moss-nano），/audio/engines 同样两套口径。
"""

from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.voice_engine import VoiceEngine, VoiceEngineType


class _FakeTtsManager:
    """内层 TTSManager 替身：只提供 get_engine_name 与 synthesize 两个边界。"""

    def __init__(self, engine_name="moss-nano"):
        self.is_initialized = True
        self._engine_name = engine_name

    def get_engine_name(self):
        return self._engine_name

    async def synthesize(self, text, **kwargs):
        return b"RIFF" + b"\x00" * 64


def _make_client(state):
    box = {"state": state}
    app = FastAPI()
    patcher = patch("neurova.api.endpoints.audio.get_app_state", lambda: box["state"])
    patcher.start()

    from neurova.api.auth import get_current_user
    from neurova.api.endpoints.audio import router

    app.include_router(router, prefix="/api/v1/audio")

    async def _fake_user():
        return {"user_id": "u-admin", "role": "admin"}

    app.dependency_overrides[get_current_user] = _fake_user
    return TestClient(app), box, patcher


@pytest.fixture
def make_client():
    patchers = []

    def _make(state):
        client, box, patcher = _make_client(state)
        patchers.append(patcher)
        return client, box

    yield _make
    for p in patchers:
        p.stop()


def test_synthesize_header_reports_real_engine_name_through_voice_engine(make_client):
    inner = _FakeTtsManager()
    client, _ = make_client({"voice_engines": {"tts": VoiceEngine(VoiceEngineType.TTS, inner)}})

    resp = client.post("/api/v1/audio/synthesize", json={"text": "测试"})

    assert resp.status_code == 200
    assert resp.headers.get("X-TTS-Engine") == "moss-nano"


def test_engines_list_reports_real_engine_name_through_voice_engine(make_client):
    inner = _FakeTtsManager()
    client, _ = make_client({"voice_engines": {"tts": VoiceEngine(VoiceEngineType.TTS, inner)}})

    resp = client.get("/api/v1/audio/engines")

    assert resp.status_code == 200
    tts = next(e for e in resp.json()["data"] if e["name"] == "tts")
    assert tts["engine"] == "moss-nano"
    assert tts["voice_engine"] is True


def test_status_reports_real_engine_name_through_voice_engine(make_client):
    inner = _FakeTtsManager()
    client, _ = make_client({"voice_engines": {"tts": VoiceEngine(VoiceEngineType.TTS, inner)}})

    resp = client.get("/api/v1/audio/status")

    assert resp.status_code == 200
    info = resp.json()["data"]["tts"]["engine_info"]
    assert info["engine_name"] == "moss-nano"
    assert info["engine_class"] == "_FakeTtsManager"


def test_voice_engine_and_fallback_paths_report_same_engine_name(make_client):
    inner = _FakeTtsManager()
    client, box = make_client({"voice_engines": {"tts": VoiceEngine(VoiceEngineType.TTS, inner)}})

    h1 = client.post("/api/v1/audio/synthesize", json={"text": "测试"}).headers.get("X-TTS-Engine")
    e1 = next(e for e in client.get("/api/v1/audio/engines").json()["data"] if e["name"] == "tts")["engine"]

    box["state"] = {"tts_manager": inner}
    h2 = client.post("/api/v1/audio/synthesize", json={"text": "测试"}).headers.get("X-TTS-Engine")
    e2 = next(e for e in client.get("/api/v1/audio/engines").json()["data"] if e["name"] == "tts")["engine"]

    assert h1 == h2 == "moss-nano"
    assert e1 == e2 == "moss-nano"
