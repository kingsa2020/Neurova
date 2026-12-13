# -*- coding: utf-8 -*-
"""mobile 连接方式配置与中继代部署写面（批次 5 Phase 7：从 mobile_pairing.py 迁出）。

迁出六条 admin 路由及四个请求模型：

- `GET/PUT /pairing/connection-config`：连接方式读/写（令牌只回掩码）；
- `POST /pairing/connection-config/preflight`：对外地址连通性预检（SSRF 守卫）；
- `POST /pairing/connection-config/remote-deploy`：SSH 代装自建中继；
- `GET /pairing/connection-config/remote-deploy/{taskId}`：代部署进度；
- `POST /pairing/connection-config/remote-undeploy`：代卸载中继。

门面 `mobile_pairing` 再导出模型与函数并 `include_router`。admin 门与门面
共用 `mobile_pairing_auth._requireAdminDep` 同一对象（`Depends` 身份与
测试 override 都按对象认）。
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from neurova.api.endpoints.mobile_pairing_auth import _requireAdminDep

router = APIRouter()


class ConnectionConfigRequest(BaseModel):
    """连接方式写入体：缺省键＝保持现值（部分更新），显式空串＝清空该字段。"""
    mode: str = Field(..., description="连接方式：auto/direct/custom/relay")
    custom_advertised_url: Optional[str] = Field(default=None, description="custom 模式的对外地址")
    relay_url: Optional[str] = Field(default=None, description="relay 模式的自建中继地址")
    relay_enrollment_token: Optional[str] = Field(default=None, description="中继准入令牌（只写）")


class PreflightRequest(BaseModel):
    url: str = Field(default="", description="待探测的对外地址；留空＝探测入站来源（auto/direct 模式）")
    path: str = Field(default="/health", description="探测路径；自建中继用 /healthz")


class RemoteDeployRequest(BaseModel):
    """代部署请求（档三）：agent 以所给 SSH 凭据登录用户服务器，代装自建中继。"""
    host: str = Field(..., description="服务器 IP/域名（SSH 目标）")
    ssh_port: int = Field(default=22, description="SSH 端口")
    username: str = Field(default="root", description="SSH 登录用户名（需 root/sudo）")
    password: Optional[str] = Field(default=None, description="SSH 密码（与 key_text 二选一）")
    key_text: Optional[str] = Field(default=None, description="SSH 私钥（PEM 文本）")
    relay_port: int = Field(default=8443, description="中继监听端口")
    domain: Optional[str] = Field(default=None, description="对外域名（缺省用 host）")
    tls_cert: Optional[str] = Field(default=None, description="服务器上 TLS 证书路径")
    tls_key: Optional[str] = Field(default=None, description="服务器上 TLS 私钥路径")


class RemoteUndeployRequest(BaseModel):
    """代卸载请求：停掉并移除服务器上的中继，连接方式退回 auto。"""
    host: str = Field(..., description="服务器 IP/域名（SSH 目标）")
    ssh_port: int = Field(default=22, description="SSH 端口")
    username: str = Field(default="root", description="SSH 登录用户名")
    password: Optional[str] = Field(default=None, description="SSH 密码")
    key_text: Optional[str] = Field(default=None, description="SSH 私钥（PEM 文本）")


#: SSRF 防护（CodeQL py/full-ssrf）：这些主机只服务于云元数据，绝不是合法的
#: 配对地址目标（预检功能 = 探测手机可达的配对地址）。
_METADATA_HOSTS = frozenset({
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.goog",
})


@router.get("/pairing/connection-config")
async def get_connection_config(_admin: dict = Depends(_requireAdminDep)):
    """连接方式配置读面（admin）：令牌只回掩码；附通道现状，面板一次取全。"""
    from neurova.tunnel.agent import getTunnelAgent
    from neurova.tunnel.connection_config import getConnectionConfig

    view = getConnectionConfig()
    view["tunnel"] = getTunnelAgent().tunnelStatus()
    return view


@router.put("/pairing/connection-config")
async def put_connection_config(body: ConnectionConfigRequest,
                                _admin: dict = Depends(_requireAdminDep)):
    """连接方式写面（admin）：落盘 + 立即重建出站 agent——改完即生效，不必重启进程。"""
    from neurova.tunnel.connection_config import applyConnectionConfig, setConnectionConfig

    try:
        setConnectionConfig(mode=body.mode,
                            customAdvertisedUrl=body.custom_advertised_url,
                            relayUrl=body.relay_url,
                            relayEnrollmentToken=body.relay_enrollment_token)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return await applyConnectionConfig()


@router.post("/pairing/connection-config/preflight")
async def preflight_connection_config(body: PreflightRequest,
                                      request: Request,
                                      _admin: dict = Depends(_requireAdminDep)):
    """对外地址连通性预检（admin）：对 `{url}{path}` 发一次真 GET，结果如实回。

    `url` 留空＝auto/direct 模式：探测**入站来源**（本次请求到达后端的那个地址，
    也是同网段手机直连会用到的地址）。任何 HTTP 应答都算"可达"（状态码原样给，
    404 也算通——那是主机可达、路径没有）；连接类失败 ok=False + 原因。
    预检是**建议读数**不是门：generate 的阻断判据在通道判定里（§8-S0.5），
    这里不替它做主。
    """
    import httpx

    url = (body.url or "").strip()
    probePath = (body.path or "/health").strip() or "/health"
    if not probePath.startswith("/"):
        raise HTTPException(status_code=422, detail="path 必须以 / 开头")
    if not url:
        # auto/direct：探入站来源（管理端浏览器到达后端的地址）
        url = str(request.base_url).rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise HTTPException(status_code=422, detail="url 必须是 http/https 的完整地址")
    # SSRF 防护（CodeQL py/full-ssrf）：预检的功能是探测「手机可达的配对地址」，
    # 云元数据地址永远不是合法目标—— admin 门 + 本守卫双保险。
    if (parts.hostname or "").lower() in _METADATA_HOSTS:
        raise HTTPException(status_code=422, detail="预检不允许指向云元数据地址（SSRF 防护）")
    target = url.rstrip("/") + probePath
    started = time.monotonic()
    try:
        # trust_env=False：预探测的是"这台地址通不通"，不能被宿主代理变量截胡
        # （AGENTS §0：代理环境的故障会伪装成目标地址的故障）。
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False,
                                     trust_env=False) as client:
            resp = await client.get(target)
        latency = round((time.monotonic() - started) * 1000, 1)
        return {"ok": True, "url": url, "status_code": resp.status_code,
                "latency_ms": latency, "error": ""}
    except Exception as e:  # noqa: BLE001 - 连不上的原因本身就是预检结果
        return {"ok": False, "url": url, "status_code": None, "latency_ms": None,
                "error": f"{type(e).__name__}: {e}"}


@router.post("/pairing/connection-config/remote-deploy")
async def post_remote_deploy(body: RemoteDeployRequest,
                             _admin: dict = Depends(_requireAdminDep)):
    """代部署（档三，admin）：发起 SSH 远程安装，返回任务 id 供面板轮询进度。

    触发即确认：面板明示 agent 将以所给凭据登录服务器执行安装；凭据加密落盘、
    只写不读；部署幂等（重复执行=更新）。
    """
    from neurova.tunnel import remote_deploy as RD

    loop = asyncio.get_running_loop()
    payload = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    try:
        return RD.startRemoteDeploy(str(_admin.get("user_id", "")), payload, loop=loop)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/pairing/connection-config/remote-deploy/{taskId}")
async def get_remote_deploy_status(taskId: str,
                                   _admin: dict = Depends(_requireAdminDep)):
    """代部署进度读面（admin）：步骤、状态、成功后的 relay_url（令牌仅掩码）。"""
    from neurova.tunnel import remote_deploy as RD

    view = RD.getDeployTask(taskId)
    if view is None:
        raise HTTPException(status_code=404, detail="部署任务不存在")
    return view


@router.post("/pairing/connection-config/remote-undeploy")
async def post_remote_undeploy(body: RemoteUndeployRequest,
                               _admin: dict = Depends(_requireAdminDep)):
    """代卸载（admin）：停掉并移除服务器上的中继，连接方式退回 auto。"""
    from neurova.tunnel import remote_deploy as RD

    loop = asyncio.get_running_loop()
    payload = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    return await asyncio.to_thread(RD.runRemoteUndeploy,
                                   str(_admin.get("user_id", "")), payload, loop)
