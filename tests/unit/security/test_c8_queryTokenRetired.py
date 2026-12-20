# -*- coding: utf-8 -*-
"""C8 残余根修：URL query 不再承载任何登录/daemon 凭证。

仓库内 web / Android / Harmony 客户端均已迁移到短时 file ticket 或 ws ticket
（或 Authorization Bearer）；旧 `?access_token=` / `?token=` 兼容通道退出，
资源端点、三类 WebSocket 与移动配对 WS 一律只认 ticket/header。
"""
from __future__ import annotations

import asyncio
import inspect

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from neurova.api import auth as auth_mod
from neurova.api import deps as deps_mod
from neurova.api.endpoints import audio as audio_mod
from neurova.api.endpoints import console as console_mod
from neurova.api.endpoints import console_files
from neurova.api.endpoints import generation as gen_ep
from neurova.api.endpoints import session_sync
from neurova.api.endpoints import workspace_files
from tests.auth_headers import pinJwtSecret

pytestmark = pytest.mark.timeout(60)


@pytest.fixture()
def queryTokenClient(monkeypatch):
    """资源端点：mock 验签只认 q-token，旧 query 回退若还在会放行到业务层。"""
    payload = {"sub": "u1", "user_id": "u1", "username": "u1", "role": "user"}
    monkeypatch.setattr(
        auth_mod, "verify_access_token", lambda tok: payload if tok == "query-token" else None
    )
    monkeypatch.setattr(auth_mod, "_user_identity", lambda p: dict(payload))
    return "query-token"


def testResourceEndpointsRejectQueryAccessToken(queryTokenClient, tmp_path, monkeypatch):
    token = queryTokenClient
    monkeypatch.setattr(console_mod, "_CONSOLE_UPLOAD_DIR", tmp_path / "uploads")

    cases = [
        (gen_ep.router, "/api/v1/generation", "/files/nope.png"),
        (console_files.router, "/api/v1/console", "/uploads/none.txt"),
        (workspace_files.router, "/api/v1/workspace", "/ghost/files/zip"),
    ]
    for router, mount, path in cases:
        app = FastAPI()
        app.include_router(router, prefix=mount)
        resp = TestClient(app).get(mount + path, params={"access_token": token})
        assert resp.status_code == 401, (
            f"{mount}{path} 仍接受 ?access_token=（实得 {resp.status_code}）"
        )


def testGenerationFileStillAcceptsHeaderAndTicket(queryTokenClient, tmp_path, monkeypatch):
    token = queryTokenClient
    app = FastAPI()
    app.include_router(gen_ep.router, prefix="/api/v1/generation")
    client = TestClient(app)
    byHeader = client.get(
        "/api/v1/generation/files/nope.png",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert byHeader.status_code == 404, f"Authorization 头被误伤：{byHeader.status_code}"


@pytest.mark.parametrize(
    "moduleName,prefix,path",
    [
        ("console", "/api/v1/console", "/ws/c1"),
        ("session_sync", "/api/v1/sync", "/ws/s1"),
        ("audio", "/audio", "/asr/stream"),
    ],
)
def testWebSocketEndpointsRejectQueryLoginToken(
    monkeypatch, moduleName, prefix, path
):
    token = "query-login-token"
    payload = {"sub": "u1", "user_id": "u1", "username": "u1", "role": "user"}
    monkeypatch.setattr(
        auth_mod, "verify_access_token", lambda tok: payload if tok == token else None
    )
    if moduleName == "audio":
        monkeypatch.setattr(audio_mod, "_create_streaming_session", lambda language: (None, None))
        module = audio_mod
    elif moduleName == "console":
        module = console_mod
    else:
        module = session_sync
    app = FastAPI()
    app.include_router(module.router, prefix=prefix)
    client = TestClient(app)

    with pytest.raises(WebSocketDisconnect) as ei:
        with client.websocket_connect(f"{prefix}{path}?token={token}") as ws:
            if moduleName == "console":
                ws.send_json({"type": "ping"})
            ws.receive_json()
    assert ei.value.code == 4401, f"{moduleName} WS 仍接受 ?token=（code={ei.value.code}）"


def testMobileWsLegacyQueryTokenIsNotVerified(monkeypatch):
    from neurova.api.endpoints import mobile_pairing as mp
    from neurova.api.endpoints.mobile_pairing_ws import runMobileWs

    class FakeWs:
        def __init__(self):
            self.query_params = {"token": "legacy-token"}
            self.headers = {}
            self.closed = None

        async def close(self, code=1000, reason=""):
            self.closed = (code, reason)

    def mustNotVerify(_token):
        raise AssertionError("移动 WS 仍在调用旧 query token 校验通道")

    monkeypatch.setattr(mp, "_verify_ws_token", mustNotVerify)
    ws = FakeWs()
    asyncio.run(runMobileWs(ws))
    assert ws.closed is not None and ws.closed[0] == 4001, ws.closed
    assert "Missing authentication" in ws.closed[1]


def testQueryTokenAuthSurfacesRetired():
    for module in (auth_mod, deps_mod):
        for name in (
            "BearerOrQuery",
            "securityWithQuery",
            "get_current_userWithQueryToken",
            "get_optional_userWithQueryToken",
            "get_current_user_allowQuery",
            "get_optional_user_allowQuery",
        ):
            assert not hasattr(module, name), f"{module.__name__}.{name} 旧 query token 入口仍在"

    deps_src = inspect.getsource(deps_mod)
    assert "verify_access_token" not in deps_src
    for module in (gen_ep, console_files, workspace_files):
        src = inspect.getsource(module)
        assert "allowQuery" not in src and "WithQueryToken" not in src, module.__name__
