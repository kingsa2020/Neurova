# -*- coding: utf-8 -*-
"""mobile 对外地址/通道判定（批次 5 Phase 12：从 mobile_pairing.py 迁出）。

迁出地址单源（`_advertisedBaseUrl`）、出站地址口径（`_wsOrigin`/
`_build_ws_url`）、地址来源读数（`_addressSource`/`_relayRouteIsUsable`）
与发码前通道判定（`_requireScannableChannel`）。

门面再导出保持 `mp._build_ws_url` 等历史调用；内部互调与对外读处经
`mobile_pairing` 模块惰性读取，`monkeypatch.setattr(MP, "_advertisedBaseUrl", ...)`
等既有替换缝不变。单源/路径/无凭据三项源码判据的扫描面随迁。
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import HTTPException

from neurova.core.logger import get_logger
from neurova.tunnel import protocol

logger = get_logger(__name__)


def _advertisedBaseUrl() -> str:

    """对外地址的**唯一**读处（设计方案 §7）。空串＝没配，退回按入站请求出地址。

    为什么需要它：服务端无固定 IP 时，入站请求那个 Host 是中继/反代的地址或局域网地址，
    照它出回连地址，手机在网外就连不上。这一条也是「一台固定域名的反代机 + DDNS」
    那条最朴素路线今天就能跑通的前提。

    来源优先级单源在 `connection_config.effectiveAdvertisedBaseUrl()`：
    面板显式选择（custom）> env 广播（auto，存量行为）；direct/relay 模式不广播
    （前者强制入站，后者的地址来自隧道路由 /t/<routeId>）。这里只收口，不另立优先级。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    from neurova.tunnel.connection_config import effectiveAdvertisedBaseUrl

    return effectiveAdvertisedBaseUrl().rstrip("/")


def _wsOrigin(request) -> tuple:

    """出地址时 `(scheme, netloc, pathPrefix)` 的来源，优先级单点在此。

    隧道 route > advertised > 入站请求（经代理时后者已由 uvicorn 的代理中间件修正）。
    为什么隧道第一：无固定 IP 场景里，只有注册上的那条 route 是手机一定够得着的入口；
    advertised 往往是家里那条会漂的地址。

    **不自己解析 `X-Forwarded-*`**：那是第二份事实源，且绕过 uvicorn 已做的受信判定
    （`forwarded_allow_ips`）——任何人都能靠塞一个头伪造来源 IP，把每 IP 限流绕成没有。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    from urllib.parse import urlsplit

    from neurova.tunnel.agent import getTunnelAgent

    status = getTunnelAgent().tunnelStatus()
    if status["configured"] and status["state"] == "via_relay" and status["route_id"]:
        relayUrl = getTunnelAgent().relayUrl
        normalized = relayUrl if "://" in relayUrl else "https://" + relayUrl
        parts = urlsplit(normalized)
        wsScheme = "wss" if parts.scheme in ("https", "wss") else "ws"
        prefix = (parts.path.rstrip("/")
                  + f"{protocol.RELAY_ROUTE_PREFIX}{status['route_id']}")
        return wsScheme, parts.netloc, prefix

    advertised = mobileModule._advertisedBaseUrl()
    if advertised:
        if "://" not in advertised:
            advertised = "http://" + advertised
        parts = urlsplit(advertised)
        secure = parts.scheme in ("https", "wss")
        return ("wss" if secure else "ws"), parts.netloc, parts.path
    parts = urlsplit(str(request.url_for("mobile_websocket")))
    secure = getattr(request.url, "scheme", "http") == "https"
    return ("wss" if secure else "ws"), parts.netloc, ""


def _build_ws_url(request) -> str:

    """设备回连地址：**路径**向路由表要，**对外口径**向 advertised 要（§6-172 批 26 ＋ §7）。

    原先这里把 `/mobile/ws` **抄在函数里**（BE-MOB-001 那次只改了 host/scheme 的来处），
    而本模块的挂载前缀由注册表给：`/api` + `/v1/mobile`（`endpoints/__init__.py:345`）。
    抄出来的那条路径在真实路由表里根本不存在——`POST /pairing/confirm` 回的 `ws_url`
    与批 25 那张"终于能扫"的二维码，发的都是同一个连不上的地址：扫完只能失败一次。

    参数面刻意收窄成"只有 request"：它不再接受任何凭证或配对码拼进 query（§4.2）。
    这条 URL 会原样进中继的访问日志，历史上 `?token=`／`?code=` 都挂在这里，
    等于让每一次中转都替我们记一次凭据。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    routePath = urlsplit(str(request.url_for("mobile_websocket"))).path
    scheme, netloc, prefix = mobileModule._wsOrigin(request)
    return f"{scheme}://{netloc}{prefix}{routePath}"


def _addressSource() -> str:

    """本次会用的地址来源（`direct` / `via_relay`）——与隧道态**可并存**，见 §5.2。"""
    from neurova.api.endpoints import mobile_pairing as mobileModule

    return "via_relay" if mobileModule._relayRouteIsUsable() else "direct"


def _relayRouteIsUsable() -> bool:

    """配了中继，且此刻真的注册上了。

    没配中继（`relayUrl` 为空）时回 False，但**这不代表不能配对**：局域网与
    「一台固定域名的反代机」两条路照走（设计方案 §7 的 advertised 优先级）。
    所以这一条只用来 gate"配了中继却没连上"那种**必然失败**的发码。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    from neurova.tunnel.agent import getTunnelAgent

    status = getTunnelAgent().tunnelStatus()
    return bool(status["configured"]) and status["state"] == "via_relay"


def _requireScannableChannel() -> None:

    """发码前的通道判定：配了中继又没注册上 ⇒ 显式 503，并点名原因。

    刻意**不**把"没配中继"也拒掉：那样会把已经跑通的局域网/自建反代配对一起打死，
    而那一面有在册判据（`test_mobile_pairing_endpoints.py`）。设计文档 §5.5 第 6 条
    写的是"M2=disabled 时拒发"，落地时收窄成"配了中继且未注册才拒"——
    差异已回写文档，不以规则的字面为准把功能杀掉（AGENTS 核心原则：规则与行为不符时改规则）。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    from neurova.tunnel.agent import getTunnelAgent

    status = getTunnelAgent().tunnelStatus()
    if status["configured"] and status["state"] != "via_relay":
        raise HTTPException(
            status_code=503,
            detail={
                "code": protocol.TUNNEL_ERROR_CODES[0],
                "message": ("中继已配置但未注册成功（当前 %s），现在生成的二维码手机扫了也连不上；"
                            "请检查中继可达性与准入凭据" % status["state"]),
                "tunnel_state": status["state"],
            },
        )
    # 连接方式（档一）的两种"选了但没配好"同样要拦：不然发出去的码照旧是张死图，
    # 只是失败原因从"中继没连上"换成"地址没填/没配"。判据在后端，不在 UI（§8-S0.5）。
    from neurova.tunnel.connection_config import getConnectionConfig

    mode = getConnectionConfig()["mode"]
    if mode == "relay" and not status["configured"]:
        raise HTTPException(
            status_code=503,
            detail={
                "code": protocol.TUNNEL_ERROR_CODES[0],
                "message": "连接方式为自建中继，但尚未配置中继地址与准入令牌——请先在配对面板填写并保存",
                "tunnel_state": status["state"],
            },
        )
    if mode == "custom" and not mobileModule._advertisedBaseUrl():
        raise HTTPException(
            status_code=503,
            detail={
                "code": protocol.TUNNEL_ERROR_CODES[0],
                "message": "连接方式为自定义对外地址，但该地址为空——请先在配对面板填写并保存",
                "tunnel_state": status["state"],
            },
        )
