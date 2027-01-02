# -*- coding: utf-8 -*-
"""R3 动作速度档设置面契约：PUT /v1/settings advanced.computer_action_speed 闭集校验与回读。"""
from __future__ import annotations

import json
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_input_speed_0123456789")

from neurova.api.endpoints import settings as SETTINGS
from neurova.core import app_settings as APPS
from tests.auth_headers import overrideIdentity

ADMIN = {"user_id": "a1", "username": "a1", "role": "admin"}


@pytest.fixture()
def settingsClient(tmp_path, monkeypatch):
    monkeypatch.setattr(
        APPS, "_settings_path", lambda path=None: tmp_path / "app_settings.json"
    )
    monkeypatch.delenv("NEUROVA_CU_ACTION_SPEED", raising=False)
    app = FastAPI()
    app.include_router(SETTINGS.router, prefix="/api")
    overrideIdentity(app, dict(ADMIN))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, tmp_path
    app.dependency_overrides.clear()


class TestComputerInputSpeedSettings:
    def testDefaultExposedAndValidValuePersists(self, settingsClient):
        client, tmp = settingsClient
        advanced = client.get("/api/v1/settings").json()["settings"]["advanced"]
        assert advanced["computer_action_speed"] == "balanced"

        resp = client.put(
            "/api/v1/settings",
            json={"settings": {"advanced": {"computer_action_speed": "FAST"}}},
        )
        assert resp.status_code == 200, resp.text
        saved = json.loads((tmp / "app_settings.json").read_text(encoding="utf-8"))
        assert saved["advanced"]["computer_action_speed"] == "fast"
        assert (
            client.get("/api/v1/settings").json()["settings"]["advanced"][
                "computer_action_speed"
            ]
            == "fast"
        )

        from neurova.computer_use.input_defaults import resolveInputPacing

        pacing = resolveInputPacing()
        assert pacing.speed == "fast" and pacing.source == "settings"

    def testInvalidValueRejectedWithoutPersisting(self, settingsClient):
        client, tmp = settingsClient
        resp = client.put(
            "/api/v1/settings",
            json={"settings": {"advanced": {"computer_action_speed": "turbo"}}},
        )
        assert resp.status_code == 400, resp.text
        savedPath = tmp / "app_settings.json"
        assert not savedPath.exists() or "computer_action_speed" not in json.loads(
            savedPath.read_text(encoding="utf-8")
        ).get("advanced", {})
