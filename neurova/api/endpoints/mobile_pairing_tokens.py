# -*- coding: utf-8 -*-
"""移动配对接入凭证：WS HMAC 密钥与一次性 ticket（自 mobile_pairing 迁出，T6 首刀）。

本模块只持两本进程内账（outstanding/spent ticket）与 HMAC 密钥：
- 票据 60 秒量级、重启即失效是**正确语义**（不建表，见原注释）；
- 密钥生产必须配置 NEUROVA_WS_SECRET，开发环境每进程随机。
路由与 WS 编排仍在 mobile_pairing；那边以同名再导出保持测试/调用面不破。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import Dict, Optional

from fastapi import HTTPException

from neurova.tunnel import protocol
from neurova.core import config
from neurova.core.logger import get_logger

logger = get_logger(__name__)

_outstanding_tickets: Dict[str, float] = {}
_spent_tickets: Dict[str, float] = {}
_dev_ws_secret: Optional[str] = None
_wsSecretLock = threading.RLock()
_LEGACY_WS_TOKEN_TTL_SECONDS = 86400


def _get_ws_secret() -> str:
    """获取 WS HMAC 密钥

    生产环境必须配置 NEUROVA_WS_SECRET，否则拒绝启动（安全设计）。
    开发环境未配置时用每进程随机密钥（显式告警，便于日志归因）。
    """
    global _dev_ws_secret

    env = os.environ.get("NEUROVA_ENV", config.get("NEUROVA_ENV", "development"))
    secret = os.environ.get("NEUROVA_WS_SECRET") or config.get("NEUROVA_WS_SECRET")

    if not secret:
        if env in ("production", "prod"):
            raise HTTPException(
                status_code=500,
                detail="NEUROVA_WS_SECRET 未配置，生产环境必须设置此环境变量",
            )
        if _dev_ws_secret is None:
            with _wsSecretLock:
                if _dev_ws_secret is None:
                    _dev_ws_secret = secrets.token_urlsafe(48)
                    logger.warning(
                        "NEUROVA_WS_SECRET 未配置：开发环境改用每进程随机 WS 密钥"
                        "（进程重启后旧凭证失效）。生产部署必须显式配置 NEUROVA_WS_SECRET。"
                    )
        secret = _dev_ws_secret

    return secret


def _issueConnectTicket(user_id: str, pairing_id: str, token_epoch: int) -> str:
    """接入凭证（短时效、**单次消费**）。

    与旧 `ws_token` 的区别不是"期限更短"这一个字：
    - 旧形态把可重放的 24h 凭证挂在 URL query 上，经中继后必然落进中继的访问日志；
    - 这里回的是**一次性**票据，用过即焚（`_consumeConnectTicket`），
      且只经 header／子协议传输（§4.2）。
    签名覆盖里带上在册 `token_epoch`，撤销后旧票一起失效（§4.8）。
    """
    nonce = secrets.token_hex(8)
    message = f"{user_id}:{pairing_id}:{token_epoch}:{int(time.time())}:{nonce}"
    signature = hmac.new(_get_ws_secret().encode(), message.encode(), hashlib.sha256).hexdigest()
    ticket = f"{message}:{signature}"
    _outstanding_tickets[ticket] = time.time() + protocol.CONNECT_TICKET_TTL_SECONDS
    _pruneTickets()
    return ticket


def _consumeConnectTicket(ticket: str) -> Optional[Dict[str, str]]:
    """校验并**消费**一张 ticket。

    三步都过才算数：签名自洽、未过期、且此前没被消费过。
    第三步是这张票与旧 token 的实质差别——旧 token 在有效期内可以无限次重放。
    """
    now = time.time()
    spent = _spent_tickets.get(ticket)
    if spent is not None and now - spent < protocol.CONNECT_TICKET_TTL_SECONDS * 2:
        return None                       # 已经用过了：一次性凭据不能第二次兑现
    info = _verify_ws_token(ticket)
    if not info:
        return None
    expiresAt = _outstanding_tickets.pop(ticket, None)
    if expiresAt is None or now > expiresAt:
        return None
    _spent_tickets[ticket] = now
    return info


def _pruneTickets() -> None:
    """回收既没在用、也没在"已消费"名单里的条目——两本账都会只增不清（P2-8 同族）。"""
    now = time.time()
    horizon = now - protocol.CONNECT_TICKET_TTL_SECONDS * 2
    for spentKey in [k for k, v in _spent_tickets.items() if v < horizon]:
        _spent_tickets.pop(spentKey, None)
    for outstandingKey in [k for k, expiresAt in _outstanding_tickets.items() if expiresAt < now]:
        _outstanding_tickets.pop(outstandingKey, None)


def _verify_ws_token(token: str) -> Optional[Dict[str, str]]:
    """验证 WebSocket Token，并回出它携带的在册 epoch。

    注意这条**只验凭据自洽**，不判设备是否还在册；在册判定在
    `getDeviceRegistry().isAdmissible()`，两半都要过才放行（§4.8 第 1 条）。
    """
    try:
        parts = token.split(":")
        if len(parts) not in (5, 6):
            return None

        user_id, pairing_id, epoch, timestamp = parts[:4]
        signature = parts[-1]
        message = ":".join(parts[:-1])
        expected_signature = hmac.new(_get_ws_secret().encode(), message.encode(), hashlib.sha256).hexdigest()

        if not hmac.compare_digest(signature, expected_signature):
            return None

        # 检查是否过期（旧形态的绝对期；S1b 由短时效 ticket + 续签取代）
        if time.time() - float(timestamp) > _LEGACY_WS_TOKEN_TTL_SECONDS:
            return None

        return {"user_id": user_id, "pairing_id": pairing_id, "token_epoch": epoch}
    except Exception as exc:
        logger.debug("WS token 校验失败（fail-closed）: %s", exc)
        return None
