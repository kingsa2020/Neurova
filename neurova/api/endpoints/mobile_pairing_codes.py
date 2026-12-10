# -*- coding: utf-8 -*-
"""移动配对码与确认限流域（T6 第二刀从 mobile_pairing.py 迁出）。

配对码账本 `_pairing_codes`、确认限流账 `_confirm_attempts`，以及它们的
生成/回收/状态判定/一次性消费辅助。路由仍留在 mobile_pairing.py，由其再导出
同名状态与函数——测试与 WS 处理器继续经 `mobile_pairing._pairing_codes`
读写同一份对象（同 mobile_pairing_tokens 的迁出范式）。
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from neurova.tunnel import protocol

_pairing_codes: Dict[str, Dict[str, Any]] = {}  # code -> pairing info

# 审计修复 (P1-8): confirm_pairing 每 IP 速率限制 —— 6 位配对码 300s TTL
# 无限流时可在窗口内枚举 (10^6/300s)。滑窗: 同 IP 5 分钟内最多 5 次尝试。
_CONFIRM_RATE_LIMIT = protocol.CONFIRM_RATE_LIMIT
_CONFIRM_RATE_WINDOW_SECONDS = protocol.CONFIRM_RATE_WINDOW_SECONDS
_confirm_attempts: Dict[str, List[float]] = {}  # ip -> [timestamp, ...]

# 审计修复 (P2-12): 单用户 WS 连接上限（口径出处在 protocol，此处只是本地别名）

def _generate_pairing_code() -> str:
    """生成 6 位数字配对码——形状与熵源的**唯一出处**在 `protocol.generateShortCode()`。

    原先这里自己写了一遍 `secrets.randbelow` 循环；配对码是认证凭据，
    它的熵源形态不允许有第二份（教义第 6 条：发现第二份定义时收口，不留并行）。
    """
    return protocol.generateShortCode()


def _prune_expired_pairing_codes() -> None:
    """P2-8: 清除已过期的配对码（原实现过期只改 status 从不 pop，dict 只增不清）。

    expires_at 已过的条目无论 pending/confirmed/expired 均回收：
    - pending 过期 → 早已不可确认；
    - confirmed 过期 → 设备已在在册注册表（`mobile_device_store`），码条目本身冗余。
    """
    now = time.time()
    expired = [code for code, p in _pairing_codes.items() if now > p.get("expires_at", 0)]
    for code in expired:
        del _pairing_codes[code]


def _check_confirm_rate_limit(ip: str) -> None:
    """confirm_pairing 每 IP 滑动窗口限流, 超限抛 429"""
    now = time.time()
    # P2-8: 时间线整条滑出窗口的 IP 连键删除, 防 _confirm_attempts 只增不清
    stale_ips = [
        k for k, ts in _confirm_attempts.items()
        if not ts or now - max(ts) >= _CONFIRM_RATE_WINDOW_SECONDS
    ]
    for k in stale_ips:
        del _confirm_attempts[k]
    attempts = _confirm_attempts.setdefault(ip, [])
    # 剔除窗口外记录
    attempts[:] = [t for t in attempts if now - t < _CONFIRM_RATE_WINDOW_SECONDS]
    if len(attempts) >= _CONFIRM_RATE_LIMIT:
        raise HTTPException(
            status_code=429,
            detail="Too many pairing attempts. Please try again later.",
        )
    attempts.append(now)

def _pairingByRef(ref: str) -> Optional[Dict[str, Any]]:
    """按 `ref` 找那条配对记录（`ref` 与 `code` 是同一条记录的两个入口，不是两套凭据）。"""
    for pairing in _pairing_codes.values():
        if pairing.get("ref") == ref:
            return pairing
    return None


def _pairingIsExpired(pairing: Dict[str, Any]) -> bool:
    """配对码绝对到期判定；缺字段按已过期处理，避免旧记录无限续命。"""
    return time.time() > float(pairing.get("expires_at", 0) or 0)


def _requireLivePairing(pairing: Dict[str, Any]) -> None:
    """未过期判定（两个入口共用，不各写一遍）。"""
    if _pairingIsExpired(pairing):
        pairing["status"] = "expired"
        raise HTTPException(status_code=410, detail="Pairing code expired")


def _consumePairingCode(code: str) -> Optional[Dict[str, str]]:
    """配对码仅用于首次接入：过期拒绝，成功认证后立即一次性消费。"""
    pairing = _pairing_codes.get(code)
    if not pairing or pairing.get("status") != "confirmed":
        return None
    if _pairingIsExpired(pairing):
        pairing["status"] = "expired"
        return None
    pairing["status"] = "used"
    return {
        "user_id": str(pairing["user_id"]),
        "pairing_id": str(pairing["pairing_id"]),
    }


def _requireExchangeablePairing(pairing: Dict[str, Any]) -> None:
    """`ref` 的一次性在这里兑现：只有 `pending` 能被兑换，`scanned` 之后不再回话。

    这就是 §10.1 那条裁定的落点——不设 `scanned → pending` 回边。
    拍下那张图的人在超时后重放，拿不到第二次地址；他要么走完这次配对，要么等它过期。
    """
    _requireLivePairing(pairing)
    if pairing["status"] != "pending":
        raise HTTPException(status_code=409, detail=f"Pairing code is {pairing['status']}")


def _requireConfirmablePairing(pairing: Dict[str, Any]) -> None:
    """确认可以发生在 `pending`（手输短码，没经过 resolve）或 `scanned`（扫过码）。"""
    _requireLivePairing(pairing)
    if pairing["status"] not in ("pending", "scanned"):
        raise HTTPException(status_code=400, detail=f"Pairing code is {pairing['status']}")
