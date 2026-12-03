# -*- coding: utf-8 -*-
"""飞牛「前端端口」网关守卫（scripts/frontend_gateway.py）。

背景：fnOS 安装向导让用户自定义**前端端口**（桌面 iframe 打开它）与**后端端口**；
前端端口需要一个常驻监听者，把 SPA 与 API 统一交给后端——本网关即该入口：
- 所有 HTTP 请求（任意方法/路径/查询串/流式响应）原样反代到 `127.0.0.1:<backend>`；
- WebSocket 升级请求双向桥接（同步面 `/api/v1/sync/ws/...` 依赖它）；
- 后端不可达时 502 诚实上报，不伪装成 200。

SPA 内容只由后端一处提供（`_registerSpaStatic`），本网关不复制静态逻辑（单一事实源）。
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

pytestmark = pytest.mark.timeout(120)


async def _buildUpstream() -> TestServer:
    app = web.Application()

    async def echo(request):
        return web.json_response({
            "path": request.path,
            "query": dict(request.query),
            "method": request.method,
            "body": (await request.text()) if request.can_read_body else "",
        })

    async def stream(request):
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/plain"})
        await resp.prepare(request)
        for chunk in (b"alpha", b"beta", b"gamma"):
            await resp.write(chunk)
        await resp.write_eof()
        return resp

    async def wsEcho(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                await ws.send_str("pong:" + msg.data)
            elif msg.type == web.WSMsgType.ERROR:
                break
        return ws

    app.router.add_route("*", "/api/v1/thing", echo)
    app.router.add_route("*", "/echo", echo)
    app.router.add_get("/stream", stream)
    app.router.add_get("/api/v1/sync/ws/room", wsEcho)
    server = TestServer(app)
    await server.start_server()
    return server


async def _buildGateway(backendPort: int):
    from scripts.frontend_gateway import buildGatewayApp

    app = buildGatewayApp(backendPort=int(backendPort))
    server = TestServer(app)
    await server.start_server()
    return server


def test_proxiesGetWithQueryAndPath():
    async def scenario():
        upstream = await _buildUpstream()
        gateway = await _buildGateway(upstream.port)
        try:
            async with ClientSession() as session:
                async with session.get(f"{gateway.make_url('/echo')}?a=1&b=two") as resp:
                    assert resp.status == 200
                    data = await resp.json()
                    assert data["path"] == "/echo"
                    assert data["query"] == {"a": "1", "b": "two"}
                    assert data["method"] == "GET"
        finally:
            await gateway.close()
            await upstream.close()

    asyncio.run(scenario())


def test_proxiesPostBodyAndStreamsResponse():
    async def scenario():
        upstream = await _buildUpstream()
        gateway = await _buildGateway(upstream.port)
        try:
            async with ClientSession() as session:
                async with session.post(f"{gateway.make_url('/api/v1/thing')}", data="payload-123") as resp:
                    assert resp.status == 200
                    data = await resp.json()
                    assert data["method"] == "POST"
                    assert data["body"] == "payload-123"
                async with session.get(f"{gateway.make_url('/stream')}") as resp:
                    assert resp.status == 200
                    assert await resp.text() == "alphabetagamma"
        finally:
            await gateway.close()
            await upstream.close()

    asyncio.run(scenario())


def test_bridgesWebSocket():
    async def scenario():
        upstream = await _buildUpstream()
        gateway = await _buildGateway(upstream.port)
        try:
            async with ClientSession() as session:
                async with session.ws_connect(f"{gateway.make_url('/api/v1/sync/ws/room')}") as ws:
                    await ws.send_str("ping")
                    msg = await ws.receive(timeout=10)
                    assert msg.type == web.WSMsgType.TEXT
                    assert msg.data == "pong:ping"
        finally:
            await gateway.close()
            await upstream.close()

    asyncio.run(scenario())


def test_unreachableBackendReports502():
    async def scenario():
        # 先取一个空闲端口再关掉，确保无人监听
        import socket

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        deadPort = sock.getsockname()[1]
        sock.close()

        gateway = await _buildGateway(deadPort)
        try:
            async with ClientSession() as session:
                async with session.get(f"{gateway.make_url('/')}") as resp:
                    assert resp.status == 502
                    data = await resp.json()
                    assert "backend" in str(data).lower() or "502" in str(data)
        finally:
            await gateway.close()

    asyncio.run(scenario())


def test_resolveListenPortsBindsEntryAndConfigured(monkeypatch):
    """入口端口（安装期固化）与配置端口不同时双绑定；相同只监听一个。"""
    from scripts.frontend_gateway import resolveListenPorts

    monkeypatch.setenv("NEUROVA_FRONTEND_PORT", "8102")
    monkeypatch.setenv("NEUROVA_ENTRY_PORT", "8100")
    assert resolveListenPorts() == [8100, 8102]

    monkeypatch.setenv("NEUROVA_FRONTEND_PORT", "8100")
    assert resolveListenPorts() == [8100]

    monkeypatch.delenv("NEUROVA_ENTRY_PORT", raising=False)
    monkeypatch.setenv("NEUROVA_FRONTEND_PORT", "8103")
    assert resolveListenPorts() == [8103]
