# -*- coding: utf-8 -*-
"""C8 残余：WebSocket 端点改用短时签名 ticket。

锁定契约：
- `POST /api/v1/auth/ws-ticket` 需登录，签发 60s ticket，绑定 scope 与 target；
- session_sync / audio ASR / console WS 接受 `?ticket=`，ticket 跨 scope 或跨
  target 使用一律 4401；
- 旧 `?token=` 兼容通道保留（移动端/旧客户端尚未迁移），但新 ticket 不能当
  Bearer access token 使用。
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from neurova.api import auth as auth_mod
from neurova.api.endpoints import audio as audio_mod
from neurova.api.endpoints import auth as auth_ep
from neurova.api.endpoints import console as console_ep
from neurova.api.endpoints import session_sync
from neurova.sync.session_sync_manager import reset_session_sync_manager
from tests.auth_headers import pinJwtSecret

pytestmark = pytest.mark.timeout(60)

_USER = {
    "sub": "u1",
    "username": "alice",
    "role": "user",
    "neuser_id": "u1",
    "tenant_id": "default",
}


@pytest.fixture()
def issue_ticket(monkeypatch):
    pinJwtSecret()
    monkeypatch.setattr(
        auth_mod,
        "verify_access_token",
        lambda tok: _USER if tok == "good" else None,
    )
    app = FastAPI()
    app.include_router(auth_ep.router, prefix="/api/v1/auth")
    client = TestClient(app)

    def _issue(scope: str, target: str = "", token: str = "good"):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return client.post(
            "/api/v1/auth/ws-ticket",
            json={"scope": scope, "target": target},
            headers=headers,
        )

    return _issue


def _ticketOf(resp) -> str:
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["expires_in"] == 60
    ticket = data["ticket"]
    assert ticket
    return ticket


class TestWsTicketIssue:
    def testRequiresLogin(self):
        app = FastAPI()
        app.include_router(auth_ep.router, prefix="/api/v1/auth")
        client = TestClient(app)
        resp = client.post("/api/v1/auth/ws-ticket", json={"scope": "sync", "target": "s1"})
        assert resp.status_code == 401

    def testIssuesShortLivedScopedTicket(self, issue_ticket):
        ticket = _ticketOf(issue_ticket("sync", "sid-1"))
        assert ticket != "good"
        assert auth_mod.verify_access_token(ticket) is None
        payload = auth_mod.decode_token(ticket)
        assert payload is not None
        assert payload["type"] == "ws_ticket"
        assert payload["scope"] == "sync"
        assert payload["target"] == "sid-1"
        assert payload["sub"] == "u1"

        identity = auth_mod.verifyWsTicket(ticket, "sync", "sid-1")
        assert identity is not None and identity["sub"] == "u1"
        assert auth_mod.verifyWsTicket(ticket, "sync", "sid-2") is None
        assert auth_mod.verifyWsTicket(ticket, "asr", "sid-1") is None

    def testRejectsUnknownScopeAndMissingSyncTarget(self, issue_ticket):
        assert issue_ticket("root", "").status_code in (400, 422)
        assert issue_ticket("sync", "").status_code in (400, 422)
        assert issue_ticket("asr", "", token="").status_code == 401

    def testExpiredWsTicketRejected(self):
        pinJwtSecret()
        expired = auth_mod.createWsTicket(
            "asr",
            {"user_id": "u1", "role": "user"},
            expires_delta=datetime.timedelta(seconds=-1),
        )
        assert auth_mod.verifyWsTicket(expired, "asr", "") is None


class TestWsEndpointsAcceptTicket:
    def testSyncWsAcceptsScopedTicket(self, issue_ticket):
        reset_session_sync_manager()
        sid = f"ws-ticket-{uuid.uuid4().hex[:8]}"
        ticket = _ticketOf(issue_ticket("sync", sid))
        app = FastAPI()
        app.include_router(session_sync.router, prefix="/api/v1/sync")
        client = TestClient(app)

        with client.websocket_connect(
            f"/api/v1/sync/ws/{sid}?channel_type=web&ticket={ticket}"
        ) as ws:
            hello = ws.receive_json()
            assert hello["type"] == "sync_hello"

        with client.websocket_connect(
            f"/api/v1/sync/ws/other-session?channel_type=web&ticket={ticket}"
        ) as ws:
            with pytest.raises(WebSocketDisconnect) as ei:
                ws.receive_json()
        assert ei.value.code == 4401

        otherScope = _ticketOf(issue_ticket("asr", ""))
        with client.websocket_connect(
            f"/api/v1/sync/ws/{sid}?channel_type=web&ticket={otherScope}"
        ) as ws:
            with pytest.raises(WebSocketDisconnect) as ei:
                ws.receive_json()
        assert ei.value.code == 4401
        reset_session_sync_manager()

    def testAsrWsAcceptsScopedTicket(self, issue_ticket, monkeypatch):
        monkeypatch.setattr(audio_mod, "_create_streaming_session", lambda language: (None, None))
        ticket = _ticketOf(issue_ticket("asr", ""))
        app = FastAPI()
        app.include_router(audio_mod.router, prefix="/audio")
        client = TestClient(app)

        with client.websocket_connect(f"/audio/asr/stream?ticket={ticket}") as ws:
            frame = ws.receive_json()
            assert frame["type"] == "error"
            assert frame["code"] == "asr_unavailable"

        syncTicket = _ticketOf(issue_ticket("sync", "sid-x"))
        with client.websocket_connect(f"/audio/asr/stream?ticket={syncTicket}") as ws:
            with pytest.raises(WebSocketDisconnect) as ei:
                ws.receive_json()
        assert ei.value.code == 4401

    def testConsoleWsAcceptsScopedTicket(self, issue_ticket):
        cid = f"cid-{uuid.uuid4().hex[:8]}"
        ticket = _ticketOf(issue_ticket("console", cid))
        app = FastAPI()
        app.include_router(console_ep.router, prefix="/api/v1/console")
        client = TestClient(app)

        with client.websocket_connect(f"/api/v1/console/ws/{cid}?ticket={ticket}") as ws:
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"

        with pytest.raises(WebSocketDisconnect) as ei:
            with client.websocket_connect(f"/api/v1/console/ws/other-cid?ticket={ticket}") as ws:
                ws.receive_json()
        assert ei.value.code == 4401
