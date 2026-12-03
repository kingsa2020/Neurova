#!/usr/bin/env python3
"""飞牛 fpk 的「前端端口」网关。

fnOS 安装向导允许用户自定义前端端口（桌面 iframe 打开它）与后端端口；桌面入口
只认一个端口，本进程就是把前端端口接住、原样转给后端（`127.0.0.1:<backend>`）：

- HTTP：任意方法/路径/查询串/请求体/流式响应（SSE）逐块透传；
- WebSocket：升级请求双向桥接（同步面 `/api/v1/sync/ws/...` 依赖它）；
- 后端不可达：502 诚实上报（`{"detail": ...}`），不伪装 200。

SPA 内容只由后端一处提供（`neurova.api.app._registerSpaStatic`），本网关不复制
静态逻辑——单一事实源，避免两条 SPA 路由实现各自漂移。
"""

from __future__ import annotations

import asyncio
import logging
import os

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web

logger = logging.getLogger("neurova.frontend_gateway")

#: 逐跳头（RFC 7230 §6.1）：只对单段连接有意义，转发必须剥离。
_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
})


def _forwardRequestHeaders(request: web.Request, backendPort: int) -> dict:
    headers = {
        name: value
        for name, value in request.headers.items()
        if name.lower() not in _HOP_BY_HOP_HEADERS
    }
    headers["Host"] = f"127.0.0.1:{backendPort}"
    forwardedFor = request.headers.get("X-Forwarded-For")
    clientIp = request.remote or ""
    headers["X-Forwarded-For"] = f"{forwardedFor}, {clientIp}" if forwardedFor else clientIp
    headers["X-Forwarded-Proto"] = request.scheme
    return headers


def _forwardResponseHeaders(upstream, backendPort: int) -> dict:
    headers = {
        name: value
        for name, value in upstream.headers.items()
        if name.lower() not in _HOP_BY_HOP_HEADERS
    }
    headers["X-Neurova-Gateway"] = f"backend:{backendPort}"
    return headers


async def _proxyHttp(request: web.Request, backendPort: int) -> web.StreamResponse:
    url = f"http://127.0.0.1:{backendPort}{request.path_qs}"
    body: object = None
    if request.can_read_body and request.method not in ("GET", "HEAD"):
        body = request.content.iter_chunked(64 * 1024)

    timeout = ClientTimeout(total=None, sock_connect=5.0, sock_read=None)
    try:
        async with ClientSession(timeout=timeout, auto_decompress=False) as session:
            async with session.request(
                request.method,
                url,
                headers=_forwardRequestHeaders(request, backendPort),
                data=body,
                allow_redirects=False,
            ) as upstream:
                response = web.StreamResponse(
                    status=upstream.status,
                    reason=upstream.reason,
                    headers=_forwardResponseHeaders(upstream, backendPort),
                )
                await response.prepare(request)
                if request.method == "HEAD":
                    await response.write_eof()
                    return response
                async for chunk in upstream.content.iter_chunked(64 * 1024):
                    await response.write(chunk)
                await response.write_eof()
                return response
    except (ClientError, OSError) as exc:
        logger.warning("后端不可达（127.0.0.1:%s）: %s", backendPort, exc)
        return web.json_response(
            {
                "detail": "Neurova 前端网关：后端不可达",
                "backend_port": backendPort,
                "error": type(exc).__name__,
            },
            status=502,
        )


async def _bridgeWebSocket(request: web.Request, backendPort: int) -> web.StreamResponse:
    clientWs = web.WebSocketResponse()
    await clientWs.prepare(request)

    url = f"http://127.0.0.1:{backendPort}{request.path_qs}"
    headers = _forwardRequestHeaders(request, backendPort)
    protocols = []
    if request.headers.get("Sec-WebSocket-Protocol"):
        protocols = [p.strip() for p in request.headers["Sec-WebSocket-Protocol"].split(",") if p.strip()]

    timeout = ClientTimeout(total=None, sock_connect=5.0, sock_read=None)
    try:
        async with ClientSession(timeout=timeout) as session:
            async with session.ws_connect(url, headers=headers, protocols=protocols) as backendWs:
                async def clientToBackend():
                    async for msg in clientWs:
                        if msg.type == WSMsgType.TEXT:
                            await backendWs.send_str(msg.data)
                        elif msg.type == WSMsgType.BINARY:
                            await backendWs.send_bytes(msg.data)
                        elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                            break
                    await backendWs.close()

                async def backendToClient():
                    async for msg in backendWs:
                        if msg.type == WSMsgType.TEXT:
                            await clientWs.send_str(msg.data)
                        elif msg.type == WSMsgType.BINARY:
                            await clientWs.send_bytes(msg.data)
                        elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                            break
                    await clientWs.close()

                await asyncio.gather(clientToBackend(), backendToClient(), return_exceptions=True)
    except (ClientError, OSError) as exc:
        logger.warning("WebSocket 后端不可达（127.0.0.1:%s）: %s", backendPort, exc)
        await clientWs.close(code=1011, message=b"backend unavailable")
    return clientWs


def buildGatewayApp(backendPort: int) -> web.Application:
    """构造纯反代网关（所有路径都交给后端；SPA 回退由后端负责）。

    `backendPort` 是后端监听端口；本进程监听「前端端口」，两者由安装向导配置。
    """
    app = web.Application(client_max_size=1024 ** 3)

    async def handle(request: web.Request) -> web.StreamResponse:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await _bridgeWebSocket(request, backendPort)
        return await _proxyHttp(request, backendPort)

    app.router.add_route("*", "/{tail:.*}", handle)
    return app


def resolveListenPorts() -> list:
    """网关监听端口集合：配置的前端端口 + 安装期固化的桌面入口端口。

    fnOS 的桌面入口 URL 在**安装期物化**（`app_service.url` 存的是
    `http://${host}:<安装时的向导值>/`），运行期改配置不会改写入口。为保证
    "改了前端端口桌面图标依旧可用"，网关同时监听两者：入口端口（安装期）与
    当前配置端口；两者相同时只监听一个。
    """
    configured = int(os.environ.get("NEUROVA_FRONTEND_PORT") or "8100")
    entry = int(os.environ.get("NEUROVA_ENTRY_PORT") or configured)
    return sorted({configured, entry})


def runGateway() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    backendPort = int(os.environ.get("NEUROVA_PORT") or "9528")
    listenHost = os.environ.get("NEUROVA_FRONTEND_HOST") or "0.0.0.0"
    ports = resolveListenPorts()
    logger.info("前端网关启动：%s 反代至 127.0.0.1:%s", ",".join(str(p) for p in ports), backendPort)

    async def serve() -> None:
        runner = web.AppRunner(buildGatewayApp(backendPort), access_log=None)
        await runner.setup()
        bound = []
        for listenPort in ports:
            try:
                await web.TCPSite(runner, listenHost, listenPort).start()
                bound.append(listenPort)
            except OSError as exc:
                # 兼容监听（安装期入口端口）可能已在重装后被别的应用占用：
                # 配置端口必须成功，入口端口失败只告警——桌面入口会随重装更新。
                if listenPort == int(os.environ.get("NEUROVA_FRONTEND_PORT") or 8100):
                    raise
                logger.warning("入口端口 %s 绑定失败（%s），继续监听配置端口", listenPort, exc)
        logger.info("监听已就绪：%s", ",".join(str(p) for p in bound))
        await asyncio.Event().wait()

    asyncio.run(serve())


if __name__ == "__main__":
    runGateway()
