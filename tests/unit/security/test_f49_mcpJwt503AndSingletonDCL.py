# -*- coding: utf-8 -*-
"""F-49：MCP 本体 `_identityFromJwt` 保留 503 语义 + `mcp_server_api` 单例 DCL。

根因：
- `_identityFromJwt` 捕获 `Exception`（含 `verify_access_token` 黑名单故障抛出的
  `HTTPException(503)`）统一返回 None → asgi_entry 把服务不可用折成 401；
- `mcp_server_api._get_mcp_server` check-then-act 无锁，首次并发调用可构造多份核心实例。
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi import HTTPException


def testIdentityFromJwtPropagates503(monkeypatch):
    import neurova.api.auth as auth
    import neurova.mcp_ontology_server as srv

    def boom(credentials):
        raise HTTPException(status_code=503, detail="blacklist unavailable")

    monkeypatch.setattr(auth, "_identityFromCredentialsOr401", boom)
    with pytest.raises(HTTPException) as exc:
        srv._identityFromJwt("tok")
    assert exc.value.status_code == 503, "黑名单故障被折成 None/401，丢失 503 语义"


def testIdentityFromJwtStillReturnsNoneOn401(monkeypatch):
    import neurova.api.auth as auth
    import neurova.mcp_ontology_server as srv

    def invalid(credentials):
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    monkeypatch.setattr(auth, "_identityFromCredentialsOr401", invalid)
    assert srv._identityFromJwt("bad-tok") is None


def testOntologyAsgiEntryReturns503Envelope(monkeypatch):
    import neurova.mcp_ontology_server as srv

    class _FakeServer:
        def streamable_http_app(self, **kwargs):
            from starlette.applications import Starlette

            return Starlette()

    monkeypatch.setattr(srv, "_SERVER", _FakeServer())
    monkeypatch.setattr(
        srv, "_identityFromJwt",
        lambda token: (_ for _ in ()).throw(HTTPException(status_code=503, detail="blacklist down")),
    )
    asgi, _lifespan = srv.build_ontology_mcp_asgi()

    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"authorization", b"Bearer some-token")],
    }
    asyncio.run(asgi(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    assert start["status"] == 503, f"ASGI 入口把 503 折成了 {start['status']}"
    assert b"blacklist down" in body


def testGetMcpServerDoubleCheckedLocking(monkeypatch):
    import neurova.api.endpoints.mcp_server_api as api
    import neurova.tool_layers.mcp_server as core

    created = []
    startBarrier = threading.Barrier(4)

    class _SlowCore:
        def __init__(self, storage=None, agent_provider=None):
            time.sleep(0.05)
            created.append(self)

    monkeypatch.setattr(api, "_MCP_SERVER", None)
    monkeypatch.setattr(core, "NeurovaMCPServer", _SlowCore)

    results = []
    errors = []

    def worker():
        try:
            startBarrier.wait(timeout=5)
            results.append(api._get_mcp_server())
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors, errors
    assert len(created) == 1, f"并发首调构造了 {len(created)} 份 MCP server 核心（无锁 check-then-act）"
    assert len({id(r) for r in results}) == 1
    assert results[0] is created[0]
