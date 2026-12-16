# -*- coding: utf-8 -*-
"""mobile 配对生成与设备在册读面（批次 5 Phase 6：从 mobile_pairing.py 迁出）。

迁出七条路由及三个请求/响应模型：

- `POST /pairing/generate`：生成配对码 + 同源二维码地址；
- `GET /pairing/qrcode/{code}`：PNG 二维码（唯一 segno 实现）；
- `GET /pairing/status/{code}`：属主轮询配对状态；
- `GET /pairing/list`：在册设备（持久注册表 + 活连接叠加）；
- `GET /pairing/devices/{id}/capabilities`：设备能力快照；
- `GET /pairing/devices/{id}/notification-events`：设备通知事件；
- `DELETE /pairing/{id}`：解除配对（epoch 撤销 + 关活连接 + 码转 revoked）。

门面 `mobile_pairing` 再导出函数与模型，`include_router` 挂路由；依赖一律
经 `mobile_pairing` 门面惰性读取（`_requireScannableChannel`/`_wsOrigin`/
`_pairing_codes`/`getDeviceRegistry`/`_ws_connections` 等），既有 monkeypatch
缝不变。JWT 门与门面共用 `mobile_pairing_auth._get_current_user_id` 同一对象。
"""

from __future__ import annotations

import base64
import time
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from neurova.api.endpoints.mobile_pairing_auth import _get_current_user_id
from neurova.core.logger import get_logger
from neurova.tunnel import protocol

logger = get_logger(__name__)
router = APIRouter()


class GeneratePairingRequest(BaseModel):
    """生成配对请求"""

    device_name: Optional[str] = Field(default=None, description="设备名称")
    device_type: str = Field(default="mobile", description="设备类型")


class GeneratePairingResponse(BaseModel):
    """生成配对响应

    `ref` 是给手机的那一份（进二维码）；`code` 是**同一条记录**的手输入口，
    不是第二个凭据体系（设计方案 §4.1）。
    """

    code: str
    ref: str
    qr_code_url: str
    expires_in: int
    pairing_id: str


class PairingStatusResponse(BaseModel):
    """配对状态响应"""

    code: str
    status: str  # pending, confirmed, expired, revoked
    device_name: Optional[str] = None
    confirmed_at: Optional[float] = None


@router.post("/pairing/generate", response_model=GeneratePairingResponse)
async def generate_pairing(
    request: Request,
    body: GeneratePairingRequest,
    user_id: str = Depends(_get_current_user_id),
):
    """生成配对码 + 二维码"""
    from neurova.api.endpoints import mobile_pairing as mobileModule

    mobileModule._requireScannableChannel()
    code = mobileModule._generate_pairing_code()
    ref = protocol.generatePairingRef()
    pairing_id = f"pair-{uuid.uuid4().hex[:12]}"
    expires_in = protocol.PAIRING_CODE_TTL_SECONDS  # 口径单源在 protocol，此处不写字面量

    # P2-8: 创建新码时顺带回收已过期码，防 _pairing_codes 只增不清
    mobileModule._prune_expired_pairing_codes()

    mobileModule._pairing_codes[code] = {
        "code": code,
        "ref": ref,
        "pairing_id": pairing_id,
        "user_id": user_id,
        "device_name": body.device_name,
        "device_type": body.device_type,
        "status": "pending",
        "created_at": time.time(),
        "expires_at": time.time() + expires_in,
    }

    # 二维码必须同源出（§6-172 批 25）：原先回的是外部渲染服务的 URL，等于把配对凭据
    # 连 ws 地址一起交给第三方，而确认后那条设备就挂到账号名下。路径由路由表自己给
    # （`url_for`），不在端点里再抄一份 `/api/v1/mobile/…`。
    qr_code_url = str(request.url_for("get_pairing_qrcode", code=code))

    return GeneratePairingResponse(
        code=code,
        ref=ref,
        qr_code_url=qr_code_url,
        expires_in=expires_in,
        pairing_id=pairing_id,
    )


@router.get("/pairing/qrcode/{code}")
async def get_pairing_qrcode(
    code: str,
    request: Request,
    user_id: str = Depends(_get_current_user_id),
):
    """配对二维码（PNG）——渲染只走渠道侧那**唯一一份** segno 实现（§6-172 批 25）。

    原先这里 `import qrcode`，而那个库**不在依赖清单**（清单里声明的是 segno），
    于是 `try` 恒定落到 `except ImportError`，回的是一张"方框里写着配对码"的 SVG 占位图：
    手机扫它扫不出任何东西，端点却承诺"获取配对二维码图片（PNG）"——失败被一张
    看着像成功的图盖住了（教义第 2 条禁止的形态）。现在渲染器全仓一处，渲染不出就显式 5xx。

    文本形状由 `protocol.pairingQrPayload()` 定（2026-11-16 按用户裁定升为**一扫配全**：
    载荷含 `ref` ＋ 对外地址 `host`，手机扫码即完成服务器档案配置与设备配对；
    host 取 `_wsOrigin()` 同源：隧道 route > advertised > 入站请求）。

    审计 API-08（2026-11-25）：读图限**配对记录属主**——原先只验登录，任何登录
    用户拿到他人的 code 就能取走那张二维码（图里是一次性配对引用 `ref`）。判据与
    `cancel_pairing` / `get_pairing_status` 同源：非属主与码不存在同形 404，不给
    枚举者确认存在性的机会。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    pairing = mobileModule._pairing_codes.get(code)
    if not pairing or pairing.get("user_id") != user_id:
        raise HTTPException(status_code=404, detail="Pairing code not found")

    # 函数内 import 与渠道侧调用方同一形态（`channel_config.py:300`），也保住测试的替换面
    from neurova.channels.qrcode_auth import generate_qrcode_image

    ws_scheme, netloc, prefix = mobileModule._wsOrigin(request)
    host = f"{'https' if ws_scheme == 'wss' else 'http'}://{netloc}{prefix}"
    png = base64.b64decode(
        generate_qrcode_image(protocol.pairingQrPayload(pairing["ref"], host))
    )
    return Response(
        content=png,
        media_type="image/png",
        headers={"Content-Disposition": f'inline; filename="qr-{code}.png"'},
    )


@router.get("/pairing/status/{code}", response_model=PairingStatusResponse)
async def get_pairing_status(code: str, user_id: str = Depends(_get_current_user_id)):
    """轮询配对状态——**只给登录本人读**（§6-172 批 28，裁定乙）。

    这两个按码回话的读面原先无门（`s08_route_auth_baseline:787` 整节 `router_deps=[]`）：
    认码回图/状态、不认回 404，而 6 位配对码是 `_generate_pairing_code` 自陈的**唯一认证凭据**，
    只有 10^6 个取值——匿名调用方拿它当枚举预言机，探到一个存在的码就能去 `confirm` 它，
    设备随即挂到别人账号名下。`confirm` 有每 IP 限流，这两个口一个都没有。

    审计 §3.1-15：登录之外还须是**配对记录属主**——他人登录后拿枚举到的码
    依然不该读出状态。非属主与码不存在同形 404，不给枚举者确认存在性的机会。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    pairing = mobileModule._pairing_codes.get(code)
    if not pairing or pairing.get("user_id") != user_id:
        raise HTTPException(status_code=404, detail="Pairing code not found")

    # 检查是否过期
    if pairing["status"] == "pending" and time.time() > pairing["expires_at"]:
        pairing["status"] = "expired"

    return PairingStatusResponse(
        code=code,
        status=pairing["status"],
        device_name=pairing.get("device_name"),
        confirmed_at=pairing.get("confirmed_at"),
    )


@router.get("/pairing/list")
async def list_paired_devices(
    user_id: str = Depends(_get_current_user_id),
):
    """列出在册设备（需 JWT 认证）——读的是**持久注册表**，不是进程记忆。

    原实现在这里做了两件不该做的事（§4.8／§4.9 实测）：

    - 「离线且配对超 24h 就删」：系统代属主删掉了他自己配的设备，且删完不吭声。
      现在长期在册，满 30 天无活动只投一个 `dormant` 提醒位，处置权在面板上。
    - 在线态只在挂载/确认/解除三个时刻快照一次，之后永不刷新：面板开着，
      「在线/离线」就是死的。现在每次读都叠加当下的活连接（`_ws_connections`）。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    devices = mobileModule.listDevicesForUser(user_id)

    return {
        "code": 0,
        "data": {
            "devices": devices,
            "total": len(devices),
        },
    }


@router.get("/pairing/devices/{pairing_id}/capabilities")
async def get_device_capabilities(
    pairing_id: str,
    user_id: str = Depends(_get_current_user_id),
):
    """读设备能力快照（设备桥 B1 读面；JWT + 属主）。

    他人设备一律 404：读面不区分「不存在」与「不是你的」，不泄露设备存在性
    （比 revoke 的 403 更严一档——读面零枚举线索）。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    registry = mobileModule.getDeviceRegistry()
    device = registry.get(pairing_id)
    if (not device or device.get("user_id") != user_id
            or device.get("state") == "revoked"):
        raise HTTPException(status_code=404, detail="Pairing not found")
    from neurova.device_bridge.registry import getDeviceBridgeRegistry

    live = getDeviceBridgeRegistry().get(pairing_id)
    return {
        "code": 0,
        "data": {
            "pairing_id": pairing_id,
            "platform": device.get("platform") or "",
            "protocol_version": int(device.get("protocol_version") or 0),
            "capabilities": registry.capabilitiesOf(pairing_id),
            "app_state": device.get("app_state") or "",
            "last_hello_at": device.get("last_hello_at"),
            "online": live is not None,
        },
    }


@router.get("/pairing/devices/{pairing_id}/notification-events")
async def get_device_notification_events(
    pairing_id: str,
    limit: int = 50,
    user_id: str = Depends(_get_current_user_id),
):
    """读设备上报的通知事件（A5 推送路径读面；JWT + 属主，他人 404）。"""
    from neurova.api.endpoints import mobile_pairing as mobileModule

    registry = mobileModule.getDeviceRegistry()
    device = registry.get(pairing_id)
    if (not device or device.get("user_id") != user_id
            or device.get("state") == "revoked"):
        raise HTTPException(status_code=404, detail="Pairing not found")
    from neurova.device_bridge import notification_ingest

    return {
        "code": 0,
        "data": {
            "pairing_id": pairing_id,
            "events": notification_ingest.readDeviceEvents(pairing_id, limit=limit),
        },
    }


@router.delete("/pairing/{pairing_id}")
async def revoke_pairing(
    pairing_id: str,
    user_id: str = Depends(_get_current_user_id),
):
    """解除配对（需 JWT 认证）——撤销的效力落在**放行判定**上，不只落在断开连接。

    今天这一口只做到「关掉当下那条连接」：在册记录被删掉后没有任何读者，
    设备随后重连照样通过（旧 token 的 HMAC 仍然自洽）。本批补上 epoch，
    并让产生这台设备的那条码一并转 `revoked`（§2.5：那个态此前从不产生，
    面板因此把「有人解除了设备」读成 404 网络故障）。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    registry = mobileModule.getDeviceRegistry()
    device = registry.get(pairing_id)
    if not device:
        raise HTTPException(status_code=404, detail="Pairing not found")

    if device["user_id"] != user_id:
        raise HTTPException(status_code=403, detail="Not your device")

    epoch = registry.revoke(pairing_id)
    if epoch is None:
        # 走到这里说明记录在读取与撤销之间消失了；诚实报错，不假装撤销成功
        raise HTTPException(status_code=409, detail="Pairing disappeared during revoke")

    # 由这条配对产生的码转 revoked：面板要能读出"是解除"，而不是"码不存在"
    for pairing in mobileModule._pairing_codes.values():
        if pairing.get("pairing_id") == pairing_id:
            pairing["status"] = "revoked"

    # 关闭当下那条活连接
    if pairing_id in mobileModule._ws_connections:
        ws = mobileModule._ws_connections.pop(pairing_id)
        try:
            await ws.close()
        except Exception as exc:  # noqa: BLE001 - 连接已断不阻断撤销结果
            logger.debug("解除配对时关闭连接失败（连接已断，不影响撤销）: %s", exc)

    return {
        "code": 0,
        "message": f"设备 '{device['device_name']}' 已解除配对",
    }
