"""
移动设备配对 API

端点:
- POST /mobile/pairing/generate   — 生成配对记录（高熵 `ref` ＋ 6 位手输短码）
- GET  /mobile/pairing/qrcode/{code} — 二维码图（文本是 `neurova://pair?ref=…`，**不含 host**）
- POST /mobile/pairing/resolve    — 扫码后换取回连地址（`ref` 一次性消费）
- POST /mobile/pairing/confirm    — 确认配对 → 一次性接入凭证 ＋ 长期设备身份
- POST /mobile/pairing/cancel     — 属主主动撤码（不等 TTL 到点）
- POST /mobile/pairing/refresh    — 接入凭证过期后由设备身份续签（不必回屏幕前重扫）
- GET  /mobile/pairing/status/{code} — 轮询配对状态（只给登录本人读）
- GET  /mobile/pairing/list       — 列出在册设备（读持久注册表）
- DELETE /mobile/pairing/{pairing_id} — 解除配对（递增 epoch ⇒ 旧凭证立即失效）
- WS   /mobile/ws                 — 凭证只走 header／子协议（`?token=` 已退役）

设计事实源：`docs/04-plans/2026-10-24-移动端扫码经中继连接无固定IP服务端设计方案.md`
（凭据与地址分离、四条状态机、S0/S1a/S1b 的分期与判据都在那里）。
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading

from neurova.core import mobile_device_store
from neurova.core.logger import get_logger
from neurova.tunnel import protocol
import secrets
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

logger = get_logger(__name__)

__all__ = ['_get_ws_secret', '_pruneTickets', '_outstanding_tickets', '_spent_tickets']  # 再导出（实现已迁 mobile_pairing_tokens）
router = APIRouter()
# 移动端回合思考档位：兼容旧三档 light/standard/deep，也接受模型级推理等级
# （模型编辑里 low/high/max 等，统一小写短标识）。语义消费点单源仍在
# chat_pipeline / llm 请求组装，此处只做入口格式校验。
_MOBILE_THINKING_EFFORTS = frozenset({"light", "standard", "deep"})


def isValidThinkingEffort(value: str) -> bool:
    """思考档位入口校验：空串允许；非空须为 1–32 位小写字母/数字/下划线/连字符。"""
    text = str(value or "").strip().lower()
    if not text:
        return True
    if len(text) > 32:
        return False
    return all(ch.isalnum() or ch in ("_", "-") for ch in text)


# ---------------------------------------------------------------------------
# Pydantic Models
# ---------------------------------------------------------------------------


class CancelPairingRequest(BaseModel):
    """面板主动撤码（§5.1 的 `aborted`：误扫/换码不必干等 300 秒）"""

    code: str = Field(..., description="要撤回的配对码")


# ---------------------------------------------------------------------------
# 配对码（一次性）与在册设备（长期）分两处存
# ---------------------------------------------------------------------------


# WebSocket 连接管理：pairing_id -> **当下**这条活连接。
# 在册设备本身不在这里——它是 `mobile_device_store` 的持久权威（§4.8）。
# 这一份只承担"现在有没有活连接"的读数，进程重启后必然为 0 条，那正是它的语义。
_ws_connections: Dict[str, WebSocket] = {}  # pairing_id -> WebSocket

# ---------------------------------------------------------------------------
# 在册设备注册表（DCL 单例，AGENTS §3）
# ---------------------------------------------------------------------------

_deviceRegistry: Optional["mobile_device_store.MobileDeviceStore"] = None
_deviceRegistryLock = threading.RLock()


def deviceStorePath() -> str:
    """在册库落点（单点解析；判据按这一条换路径，不另写第二份 env 拼接）。"""
    return mobile_device_store.dbPathForNewStore()


def getDeviceRegistry() -> "mobile_device_store.MobileDeviceStore":
    global _deviceRegistry
    if _deviceRegistry is None:
        with _deviceRegistryLock:
            if _deviceRegistry is None:
                _deviceRegistry = mobile_device_store.MobileDeviceStore(deviceStorePath())
    return _deviceRegistry


def resetDeviceRegistry() -> None:
    """释放并清空单例——「进程重启」语义的唯一可测形态（先例 `reset_config_manager()`）。

    必须连连接一起关：留着旧句柄，下一个用例以为自己在重启后的进程里跑，
    其实读的还是上一份状态——那是一条假绿。
    """
    global _deviceRegistry
    with _deviceRegistryLock:
        if _deviceRegistry is not None:
            _deviceRegistry.close()
        _deviceRegistry = None



# HMAC 密钥（用于生成 WS Token）
# 审计 §3.1-14：不再保留源码内硬编码开发密钥——读过源码的任何人都能在
# 未配置 NEUROVA_WS_SECRET 的部署伪造旧凭证。开发环境改用
# **每进程随机**密钥（接入票据本就进程内单次消费，跨进程失效是既有语义）；
# 生产环境未配置仍然拒绝启动。


# 取消标记（资源修复 #3, 台账 2026-09-11）：仅在对应 chat:send 流式执行生命周期内
# 有效——_handle_chat_send 开始时消费残留标记（孤儿取消不误杀下一次发送）、
# 流终态弹出；无在流会话消费的孤儿标记按 _CANCELLED_SESSIONS_MAX 封顶逐出最旧。
_CANCELLED_SESSIONS_MAX = 512
_cancelled_sessions: Dict[str, bool] = {}

# B-6 (台账 2026-09-11): chat:send spawn 的独立流式 task 引用集
# （参照 multi_model_client._pending_tasks 姿势）——持强引用防 GC 回收
# 未完成 task，done_callback 自动 discard。
_chat_tasks: Set["asyncio.Task"] = set()




# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------








from neurova.api.endpoints.mobile_pairing_tokens import (  # noqa: F401  再导出：票据/密钥已迁出（T6）
    _consumeConnectTicket,
    _get_ws_secret,
    _issueConnectTicket,
    _pruneTickets,
    _verify_ws_token,
    _outstanding_tickets,
    _spent_tickets,
)

# 配对码/确认限流实现已迁出（T6 第二刀）；再导出保持 `mobile_pairing._pairing_codes`
# / `_check_confirm_rate_limit` 等历史引用与 monkeypatch 路径不破。
from neurova.api.endpoints.mobile_pairing_codes import (  # noqa: F401
    _CONFIRM_RATE_LIMIT,
    _CONFIRM_RATE_WINDOW_SECONDS,
    _check_confirm_rate_limit,
    _confirm_attempts,
    _consumePairingCode,
    _generate_pairing_code,
    _pairingByRef,
    _pairingIsExpired,
    _pairing_codes,
    _prune_expired_pairing_codes,
    _requireConfirmablePairing,
    _requireExchangeablePairing,
    _requireLivePairing,
)

# WS 连接管理已迁出（T6 第三刀）；再导出保持 `mp.MobileConnectionManager`
# / `mp.MAX_CONNECTIONS_PER_USER` 历史访问与测试单例重置缝不破。
from neurova.api.endpoints.mobile_pairing_connections import (  # noqa: F401
    MAX_CONNECTIONS_PER_USER,
    MobileConnectionManager,
)

# 设备注册/订阅处理已迁出（T6 第四刀）；再导出保持 `mobile_pairing._handle_device_*`
# / `_scopeKeyAdmissible` 历史引用与 monkeypatch 路径不破。
from neurova.api.endpoints.mobile_pairing_devices import (  # noqa: F401
    _handle_device_hello,
    _handle_device_task,
    _handle_scope_change,
    _scopeKeyAdmissible,
)

# 配对确认/续签写面已迁出（T6 第五刀）；再导出保持 `mp.confirm_pairing` /
# `mp.ConfirmPairingRequest` 等历史引用与直接调用路径不破。
from neurova.api.endpoints.mobile_pairing_confirm import (  # noqa: F401
    ConfirmPairingRequest,
    ConfirmPairingResponse,
    RefreshPairingRequest,
    RefreshPairingResponse,
    ResolvePairingRequest,
    ResolvePairingResponse,
    confirm_pairing,
    refresh_pairing,
    resolve_pairing,
)
from neurova.api.endpoints.mobile_pairing_confirm import router as _confirmRouter

router.include_router(_confirmRouter)

# JWT 依赖已迁出（T6 第六刀）；再导出保持 `mp._get_current_user_id` / `mp.security`
# 历史引用（FastAPI 的 Depends 与测试 override 都按对象认，门面与新路由共用同一对象）。
from neurova.api.endpoints.mobile_pairing_auth import (  # noqa: F401
    _get_current_user_id,
    _requireAdminDep,
    security,
)

# 配对生成/设备在册读面已迁出（T6 第六刀）；再导出保持 `mp.generate_pairing` /
# `mp.GeneratePairingRequest` 等历史引用与直接调用路径不破。
from neurova.api.endpoints.mobile_pairing_registry import (  # noqa: F401
    GeneratePairingRequest,
    GeneratePairingResponse,
    PairingStatusResponse,
    generate_pairing,
    get_device_capabilities,
    get_device_notification_events,
    get_pairing_qrcode,
    get_pairing_status,
    list_paired_devices,
    revoke_pairing,
)
from neurova.api.endpoints.mobile_pairing_registry import router as _registryRouter

router.include_router(_registryRouter)

# 连接方式配置/中继代部署写面已迁出（T6 第七刀）；再导出保持
# `mp.put_connection_config` / `mp.RemoteDeployRequest` 等历史引用不破。
from neurova.api.endpoints.mobile_pairing_tunnel import (  # noqa: F401
    ConnectionConfigRequest,
    PreflightRequest,
    RemoteDeployRequest,
    RemoteUndeployRequest,
    get_connection_config,
    get_remote_deploy_status,
    post_remote_deploy,
    post_remote_undeploy,
    preflight_connection_config,
    put_connection_config,
)
from neurova.api.endpoints.mobile_pairing_tunnel import router as _tunnelRouter

router.include_router(_tunnelRouter)

# 回合收发实现已迁出（T6 第八刀）；再导出保持 `mp._handle_chat_send` 历史
# 调用与测试 patch 缝不破。
from neurova.api.endpoints.mobile_pairing_chat import (  # noqa: F401
    _handle_chat_cancel,
    _handle_chat_send,
    _run_chat_stream,
    _sendToolResultDerivedEvents,
)
# WS 消息处理器已迁出（T6 第九刀）；再导出保持 `mp._handle_*` 历史调用与
# `patch.object(mp, "_handle_session_list", ...)` 等替换缝不破。
from neurova.api.endpoints.mobile_pairing_ws_handlers import (  # noqa: F401
    _handle_agent_switch,
    _handle_artifact_content,
    _handle_context_composition,
    _handle_model_list,
    _handle_session_create,
    _handle_session_list,
    _handle_ws_message,
)
# WS 主循环已迁出（T6 第十刀）；再导出保持 `mp.mobile_websocket` 历史调用
# 与注册表放行判据的扫描面。
from neurova.api.endpoints.mobile_pairing_ws import (  # noqa: F401
    runMobileWs,
)
# 对外地址/通道判定已迁出（T6 第十一刀）；再导出保持 `mp._build_ws_url` 等
# 历史调用与 `monkeypatch.setattr(MP, "_advertisedBaseUrl", ...)` 替换缝。
from neurova.api.endpoints.mobile_pairing_address import (  # noqa: F401
    _addressSource,
    _advertisedBaseUrl,
    _build_ws_url,
    _relayRouteIsUsable,
    _requireScannableChannel,
    _wsOrigin,
)



# ---------------------------------------------------------------------------
# MobileConnectionManager
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# WS 消息处理函数（M0.5.2）
# ---------------------------------------------------------------------------


def _appendTurnTimeline(agent_id: str, session_id: str, event: Dict[str, Any]) -> None:
    """移动回合事件落会话时间线（append-only JSONL，与 console 对话面同仓）。

    卡片（思考/工具/产出物/计划/审批）与用户消息借此可从历史重放——否则
    只活在当轮 WS 推送里，重开会话即消失。fail-soft：时间线是增强面，
    任何失败只丢增强、绝不阻断对话主链路。
    """
    try:
        from neurova.session_repository import get_session_repository

        get_session_repository().append_timeline_event(agent_id, session_id, event)
    except Exception:  # noqa: BLE001 — 时间线是增强，不翻案本轮
        pass




_ARTIFACT_WS_MAX_BYTES = 2 * 1024 * 1024








# 回合收发实现已迁入 mobile_pairing_chat.py（T6 第八刀），
# 顶部再导出；WS 主循环仍按原名调用，patch 缝不变。












# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/pairing/tunnel/status")
async def get_tunnel_status(user_id: str = Depends(_get_current_user_id)):
    """通道此刻的状态（设计方案 §5.2／§6.1）——面板徽标的唯一读处。

    为什么要有这一口：`relay_down` 时发出去的二维码是一张**扫不出的图**（手机连不上那个
    入口）。没有这条读数，面板只能在"等待扫码"上一直挂着，用户等满 300 秒才知道坏了——
    这正是 AGENTS §2 说的"把故障渲染成进行中"。
    """
    from neurova.tunnel.agent import getTunnelAgent

    status = getTunnelAgent().tunnelStatus()
    status["address_source"] = _addressSource()
    return {"code": 0, "data": status}


# 连接方式（档一）的写面只给管理员：它是**全局**配置（影响所有用户的配对地址），
# 且准入令牌是机密——读写口都过角色门，令牌只回掩码。
# 连接方式配置/中继代部署写面已迁入 mobile_pairing_tunnel.py（T6 第七刀），
# 顶部再导出模型/函数并 include 子路由；admin 门与门面共用 auth 模块同一对象。








@router.post("/pairing/cancel", response_model=dict)
async def cancel_pairing(body: CancelPairingRequest, user_id: str = Depends(_get_current_user_id)):
    """属主主动撤码：`pending/scanned → aborted`（§5.1）。

    没有这一口，误扫或"这张图不想再挂着了"只能干等 300 秒——
    §10.1 里"不设宽限计时器"的前提正是**人随时能撤**，两者是一套，不能只做一半。

    审计 §3.1-15：撤码限**配对记录属主本人**——任何登录用户都能撤别人的码，
    等于可远程打断他人正在进行的配对。非属主与码不存在同形 404（配对码本身
    就是认证凭据，不向非属主确认存在性）。
    """
    pairing = _pairing_codes.get(body.code)
    if not pairing or pairing.get("user_id") != user_id:
        raise HTTPException(status_code=404, detail="Pairing code not found")
    if pairing["status"] not in ("pending", "scanned"):
        raise HTTPException(status_code=409, detail=f"Pairing code is {pairing['status']}")

    pairing["status"] = "aborted"
    return {"code": 0, "message": "配对码已撤回", "status": "aborted"}


def listDevicesForUser(userId: str) -> List[Dict[str, Any]]:
    """在册设备读数单源（REST /pairing/list 与 MCP device_status 共用，批三 B6）：
    持久注册表 + 当下活连接叠加，属主过滤只在这一处。"""
    return getDeviceRegistry().listForUser(
        userId, livePairingIds=set(_ws_connections), now=time.time())


# 设备注册/订阅处理实现已迁入 mobile_pairing_devices.py（T6 第四刀），
# 顶部再导出；WS 主循环仍按原名调用，patch 缝不变。


def _ticketFromHandshake(websocket: WebSocket) -> Optional[str]:
    """从握手取接入凭证：只认 header 或子协议，不从 URL query 取凭证。

    为什么不能把凭证放在 URL：这条 URL 会原样进中继的访问日志，而日志的保留期
    和可见面都不在我们手里（§4.2）。Harmony 侧早就在发 `Authorization` 头
    （`WebSocketAdapter.ets:123-127`），浏览器侧走子协议名，两条都够用了。
    """
    header = websocket.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    subprotocol = websocket.headers.get("sec-websocket-protocol", "")
    for offered in (item.strip() for item in subprotocol.split(",")):
        if offered.startswith(protocol.NEUROVA_AUTH_SUBPROTOCOL + "."):
            return offered.split(".", 1)[1]
    return None


@router.websocket("/ws")
async def mobile_websocket(websocket: WebSocket):
    """移动设备 WebSocket 连接（实现已迁 mobile_pairing_ws.runMobileWs）。

    两条通道按可信度排序：一次性接入凭证（header／子协议）→ 配对码（仅首次接入，
    过期/已用/撤销均拒绝，成功后立即消费）。旧 `?token=` 兼容通道已退役。
    """
    return await runMobileWs(websocket)
