"""OPT-04：渠道业务写路径不得吞掉存储/连接故障后报成功。"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_opt04_channel")

from neurova.api.auth import get_current_user
from neurova.api.endpoints import channel_config as channelConfig
from neurova.api.endpoints import set_app_state
from neurova.channels.manager import ChannelManager

ADMIN = {"user_id": "root", "username": "root", "role": "admin"}


class FailingAdapter:
    channel_type = "feishu"
    is_connected = True

    def __init__(self, connectResult=True, disconnectError=False):
        self.connectResult = connectResult
        self.disconnectError = disconnectError

    def set_event_callback(self, callback):
        self.eventCallback = callback

    async def connect(self):
        if isinstance(self.connectResult, Exception):
            raise self.connectResult
        return self.connectResult

    async def disconnect(self):
        if self.disconnectError:
            raise OSError("disconnect unavailable")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    set_app_state({"agents": {
        "default": SimpleNamespace(config=SimpleNamespace(owner_user_id=None)),
        "target": SimpleNamespace(config=SimpleNamespace(owner_user_id="root")),
    }})
    ChannelManager._instance = None
    app = FastAPI()
    app.include_router(channelConfig.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: dict(ADMIN)
    with TestClient(app, raise_server_exceptions=False) as testClient:
        yield testClient
    app.dependency_overrides.clear()
    ChannelManager._instance = None
    set_app_state(None)


def _seedSource():
    channelConfig._save_store({"version": 2, "agents": {"default": {
        "feishu": {"channel_type": "feishu", "enabled": True,
                   "app_id": "bot", "app_secret": "secret", "extra": {}},
    }}})


def _saveBody():
    return {"channel_type": "feishu", "enabled": True,
            "app_id": "bot", "app_secret": "secret", "extra": {}}


@pytest.mark.parametrize("endpoint,body", [
    ("/api/v1/channel-configs", _saveBody()),
    ("/api/v1/channel-configs/migrate-agent",
     {"from_agent_id": "default", "to_agent_id": "target"}),
])
def test_corruptStoreIsRejectedWithoutOverwritingOriginal(client, endpoint, body):
    configPath = channelConfig._configFile()
    configPath.write_text('{"version": 2, "agents":', encoding="utf-8")
    original = configPath.read_bytes()

    response = client.post(endpoint, params={"agent_id": "default"}, json=body)

    assert response.status_code == 500, response.text
    assert configPath.read_bytes() == original


@pytest.mark.parametrize("connectResult", [False, OSError("connect unavailable")])
def test_saveConnectionFailureIsNotReportedAsSuccess(client, monkeypatch, connectResult):
    monkeypatch.setattr(channelConfig, "_create_adapter",
                        lambda *args, **kwargs: FailingAdapter(connectResult))

    response = client.post("/api/v1/channel-configs", json=_saveBody())

    assert response.status_code == 502, response.text
    assert "success" not in response.json()
    assert "feishu" in response.json()["detail"]


def test_saveOldDisconnectFailureStopsBeforeOwnershipWrite(client, monkeypatch):
    _seedSource()
    original = channelConfig._configFile().read_bytes()
    registry = channelConfig.get_channel_manager()
    registry.register_adapter(FailingAdapter(disconnectError=True), agent_id="default")
    monkeypatch.setattr(channelConfig, "_create_adapter",
                        lambda *args, **kwargs: FailingAdapter())

    response = client.post("/api/v1/channel-configs", json=_saveBody())

    assert response.status_code == 502, response.text
    assert channelConfig._configFile().read_bytes() == original


@pytest.mark.parametrize("failure", ["factory", "connect", "false"])
def test_migrationRuntimeFailureNamesPersistedMove(client, monkeypatch, failure):
    _seedSource()

    def createAdapter(*args, **kwargs):
        if failure == "factory":
            raise OSError("factory unavailable")
        result = OSError("connect unavailable") if failure == "connect" else False
        return FailingAdapter(result)

    monkeypatch.setattr(channelConfig, "_create_adapter", createAdapter)
    response = client.post("/api/v1/channel-configs/migrate-agent",
                           json={"from_agent_id": "default", "to_agent_id": "target"})

    assert response.status_code == 502, response.text
    detail = response.json()["detail"]
    assert "feishu" in detail and "target" in detail
    store = channelConfig._load_store()
    assert store["agents"]["default"] == {}
    assert "feishu" in store["agents"]["target"]


def test_pluginFactoryFailureIsNotDowngradedToConfigOnly(monkeypatch):
    from neurova.channels import plugin_channels

    class BrokenRegistry:
        def create_adapter(self, channelType, config):
            raise OSError("plugin unavailable")

    monkeypatch.setattr(plugin_channels, "get_plugin_channel_registry", lambda: BrokenRegistry())
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as failure:
        channelConfig._create_adapter("custom", channelConfig.ChannelConfig(channel_type="custom"))

    assert failure.value.status_code == 502
    assert "plugin unavailable" in failure.value.detail


def test_unreadableWechatTokenIsNotTreatedAsMissingToken(tmp_path, monkeypatch):
    tokenPath = tmp_path / "token"
    tokenPath.write_text("token", encoding="utf-8")
    realReadText = type(tokenPath).read_text

    def deniedRead(path, *args, **kwargs):
        if path == tokenPath:
            raise PermissionError("token denied")
        return realReadText(path, *args, **kwargs)

    from pathlib import Path

    monkeypatch.setattr(Path, "read_text", deniedRead)
    with pytest.raises(PermissionError, match="token denied"):
        channelConfig._read_token_file(str(tokenPath))
