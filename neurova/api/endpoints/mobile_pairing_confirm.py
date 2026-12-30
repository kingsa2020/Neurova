# -*- coding: utf-8 -*-
"""mobile 配对确认/续签写面（批次 5 Phase 5：从 mobile_pairing.py 迁出）。

迁出三条匿名/设备身份写入口及它们的请求/响应模型：

- `POST /pairing/resolve`：扫码 ref 一次性消费为回连地址；
- `POST /pairing/confirm`：ref/code 二选一确认，回一次性 ticket + 长期设备密钥；
- `POST /pairing/refresh`：接入凭证过期后按设备身份续签（不动在册状态）。

`cancel`/`status` 仍留门面（JWT 属主门依赖门面实现）。路由前缀与本模块
router 一致，门面 `include_router` 后再导出同名符号与模型，历史
`mobile_pairing.confirm_pairing` / `ConfirmPairingRequest` 引用不破。

门面依赖（`_build_ws_url`/`_pairing_codes`/`_pairingByRef`/`_issueConnectTicket`/
`_check_confirm_rate_limit`/`getDeviceRegistry` 等）一律经 `mobile_pairing`
模块惰性读取，既有 monkeypatch 缝不变。
"""

from __future__ import annotations

import secrets
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from neurova.tunnel import protocol

router = APIRouter()


class ResolvePairingRequest(BaseModel):
    """手机端扫码后换取回连地址的请求（匿名口，只凭一次性 `ref`）"""

    ref: str = Field(..., description="二维码里的高熵一次性引用")


class ResolvePairingResponse(BaseModel):
    """回连地址——**不含任何凭证**：地址可以进日志，凭据不行（§4.2）"""

    ws_url: str
    pairing_id: str
    expires_in: int
    status: str


class ConfirmPairingRequest(BaseModel):
    """确认配对请求

    `ref`（扫码来）与 `code`（手输来）二选一；两个入口指向同一条配对记录。
    """

    ref: Optional[str] = Field(default=None, description="二维码里的 ref")
    code: Optional[str] = Field(default=None, description="手输的 6 位配对码")
    device_name: Optional[str] = Field(default=None, description="设备名称")
    device_type: Optional[str] = Field(default=None, description="设备类型/平台（harmony/android 等）")
    device_id: Optional[str] = Field(default=None, description="设备 ID")


class ConfirmPairingResponse(BaseModel):
    """确认配对响应

    `device_secret` 只在这一次回出（库里存的是它的摘要）：它是"这台设备是谁"的凭据，
    之后每次续签用它换**短时效**的 `connect_ticket`，不再需要回到屏幕前扫码。
    """

    success: bool
    connect_ticket: Optional[str] = None
    ws_url: Optional[str] = None
    device_secret: Optional[str] = None
    pairing_id: Optional[str] = None
    message: str
    expires_in: int


class RefreshPairingRequest(BaseModel):
    """接入凭证续签：设备身份（`pairing_id` + `device_secret`）＋一次性 `challenge`"""

    pairing_id: str
    device_secret: str
    challenge: str = Field(default="", description="与本张 ticket 绑定的随机数")


class RefreshPairingResponse(BaseModel):
    """续签只换凭证，**不动在册状态**（§5.1b 判据）"""

    connect_ticket: str
    pairing_id: str
    expires_in: int
    message: str = "已续签"


@router.post("/pairing/resolve", response_model=ResolvePairingResponse)
async def resolve_pairing(request: Request, body: ResolvePairingRequest):
    """扫码后换取回连地址（手机端调用，无需 JWT）。

    这一步把「谁」翻译成「在哪」：载荷里只有 ref，地址是**现在**算出来的，
    所以服务端换了出口（DDNS 漂移、中继重注册）不影响已经发出去的那张图。
    `ref` 在此**一次性消费**——`pending → scanned`，同一张图第二次兑换必被拒（§10.1）。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    mobileModule._check_confirm_rate_limit(
        request.client.host if request.client else "unknown")

    if not protocol.isPairingRefShape(body.ref):
        raise HTTPException(status_code=404, detail="Unknown pairing reference")

    pairing = mobileModule._pairingByRef(body.ref)
    if not pairing:
        raise HTTPException(status_code=404, detail="Unknown pairing reference")
    mobileModule._requireExchangeablePairing(pairing)

    pairing["status"] = "scanned"
    pairing["scanned_at"] = time.time()

    return ResolvePairingResponse(
        ws_url=mobileModule._build_ws_url(request),
        pairing_id=pairing["pairing_id"],
        # 剩下的窗口按原 TTL 算：不另起一个计时器，否则面板与手机看到的倒计时会分叉
        expires_in=max(0, int(pairing["expires_at"] - time.time())),
        status="scanned",
    )


@router.post("/pairing/confirm", response_model=ConfirmPairingResponse)
async def confirm_pairing(request: Request, body: ConfirmPairingRequest):
    """确认配对（手机端调用，无需 JWT）——`ref`（扫码）或 `code`（手输）二选一。

    回两样东西：一次性接入凭证 `connect_ticket` 与长期设备身份 `device_secret`。
    地址里**不带任何凭证**（§4.2）：这条 URL 会进中继的访问日志，凭证不能跟着它走。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    mobileModule._check_confirm_rate_limit(
        request.client.host if request.client else "unknown")

    if body.ref:
        if not protocol.isPairingRefShape(body.ref):
            raise HTTPException(status_code=404, detail="Invalid pairing reference")
        pairing = mobileModule._pairingByRef(body.ref)
    elif body.code:
        pairing = mobileModule._pairing_codes.get(body.code)
    else:
        raise HTTPException(status_code=422, detail="Either ref or code is required")

    if not pairing:
        raise HTTPException(status_code=404, detail="Invalid pairing code")
    mobileModule._requireConfirmablePairing(pairing)

    # 确认配对
    pairing["status"] = "confirmed"
    pairing["confirmed_at"] = time.time()
    pairing["device_name"] = body.device_name or pairing.get("device_name") or "Unknown Device"
    # 设备类型以确认请求为准（平台归属：harmony/android）；缺省沿用发码记录/回落 mobile
    pairing["device_type"] = body.device_type or pairing.get("device_type") or "mobile"
    pairing["device_id"] = body.device_id

    # 设备身份：长期密钥只在这一次回出，库里存它的摘要（§4.7）
    deviceSecret = secrets.token_urlsafe(32)
    registry = mobileModule.getDeviceRegistry()
    registry.register(
        pairingId=pairing["pairing_id"],
        userId=pairing["user_id"],
        deviceName=pairing["device_name"],
        deviceType=pairing["device_type"],
        deviceId=body.device_id or "",
        deviceSecret=deviceSecret,
    )

    ticket = mobileModule._issueConnectTicket(
        pairing["user_id"], pairing["pairing_id"],
        registry.epochOf(pairing["pairing_id"]) or 0)

    return ConfirmPairingResponse(
        success=True,
        connect_ticket=ticket,
        ws_url=mobileModule._build_ws_url(request),
        device_secret=deviceSecret,
        pairing_id=pairing["pairing_id"],
        message="配对成功",
        expires_in=protocol.CONNECT_TICKET_TTL_SECONDS,
    )


@router.post("/pairing/refresh", response_model=RefreshPairingResponse)
async def refresh_pairing(request: Request, body: RefreshPairingRequest):
    """接入凭证过期后由**设备身份**续签（§10.2 已裁＝丙）。

    这一口的存在就是为了让"关机过夜／飞行模式一天"不必回到屏幕前重扫：
    旧形态只在 `confirm` 时铸一次凭证，超窗口即永久失效，而仓内没有任何再签发路径。

    判据三条，缺一就退回旧问题：设备身份必须验、设备必须**仍在册**、
    且**不改在册状态**（改了就等于把续签做成了重新配对）。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    mobileModule._check_confirm_rate_limit(
        request.client.host if request.client else "unknown")

    registry = mobileModule.getDeviceRegistry()
    if not registry.verifyDeviceSecret(body.pairing_id, body.device_secret):
        raise HTTPException(status_code=403, detail="device_deregistered_or_not_this_device")
    device = registry.get(body.pairing_id)
    if not registry.isAdmissible(body.pairing_id, registry.epochOf(body.pairing_id)):
        raise HTTPException(status_code=410, detail="device_deregistered")

    ticket = mobileModule._issueConnectTicket(
        device["user_id"], body.pairing_id, registry.epochOf(body.pairing_id) or 0)

    return RefreshPairingResponse(
        connect_ticket=ticket,
        pairing_id=body.pairing_id,
        expires_in=protocol.CONNECT_TICKET_TTL_SECONDS,
    )
