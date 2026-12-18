# -*- coding: utf-8 -*-
"""F-25：console_ws 无 Agent 显式 error（不再 Echo 假成功）；WS 会话复用校验属主。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token
from neurova.api.endpoints import console as consoleModule
from tests.auth_headers import pinJwtSecret


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(consoleModule.router, prefix="/api/v1/console")
    return TestClient(app)


@pytest.fixture()
def user_token():
    pinJwtSecret()
    return create_access_token({"sub": "ws-user-1", "username": "wsu", "role": "user"})


def testWsChatWithoutAgentReturnsErrorNotEcho(client, user_token, monkeypatch):
    monkeypatch.setattr(consoleModule, "get_agent_instance", lambda *a, **k: None)
    monkeypatch.setattr(consoleModule, "defaultAgentId", lambda: "default")
    monkeypatch.setattr(consoleModule, "_agentAccessible", lambda *a, **k: True)

    with client.websocket_connect(f"/api/v1/console/ws/c1?token={user_token}") as ws:
        ws.send_json({"type": "chat", "message": "你好", "session_id": "s-new"})
        frame = ws.receive_json()

    assert frame.get("type") == "error", f"无 Agent 仍返回假成功帧: {frame}"
    assert "Echo:" not in str(frame)


def testWsChatRejectsForeignSessionOwner(client, user_token, monkeypatch):
    calls = []

    class FakeAgent:
        async def chat(self, message, **kwargs):
            calls.append((message, kwargs))
            return "should-not-be-called"

    monkeypatch.setattr(consoleModule, "get_agent_instance", lambda *a, **k: FakeAgent())
    monkeypatch.setattr(consoleModule, "defaultAgentId", lambda: "default")
    monkeypatch.setattr(consoleModule, "_agentAccessible", lambda *a, **k: True)
    monkeypatch.setattr(
        consoleModule, "get_session_repository",
        lambda: SimpleNamespace(find_session=lambda sid: {"session_id": sid, "user_id": "other-user"}),
    )

    with client.websocket_connect(f"/api/v1/console/ws/c2?token={user_token}") as ws:
        ws.send_json({"type": "chat", "message": "hi", "session_id": "s-foreign"})
        frame = ws.receive_json()

    assert frame.get("type") == "error", f"他人会话未被拒绝: {frame}"
    assert calls == [], "越权会话仍调用 agent.chat"
