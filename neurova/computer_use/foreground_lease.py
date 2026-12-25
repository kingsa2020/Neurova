# -*- coding: utf-8 -*-
"""前台输入租约（C1-0，reference_ag 加固批）——跨会话互斥的单一事实源。

此前租约状态（``_foregroundLease`` 模块级 dict）长在 computer_tools.py 里，
REST 手动面（/computer/click|type|scroll）想领租约就得反向 import ToolExecutor
实例或裸碰私有 dict——于是手动面干脆不领（并发洞：agent 注入与手动操控互不
互斥）。本模块把租约提为模块级单源：executor 方法与 REST gate 消费同一把锁、
同一份状态，双向互斥可判。

语义（P2-5 原契约不变）：
- 单槽：整个进程一次只允许一个持有者注入前台输入（本地物理鼠标键盘是宿主
  级单例——跨租户互斥是物理事实而非缺陷，C1-2 批注释钉死）；
- 空闲→持有；本持有者重入→放行（并滑动续期）；他者持有→None（调用方转
  controller_busy，retry=never）；
- 释放仅本持有者 token 生效（防误清他人租约）。

§3.3-5 TTL：默认租约 LEASE_TTL_SECONDS=600s 自动过期（异常路径漏 finally 不会
永久占用），每次读取/重新领取先清理过期持有者；显式人工接管可传 ttlSeconds=0
表示不过期（人工可随时 release）。

线程安全：threading.RLock；工具路径经 desktop 车道串行，REST 路径持锁窗口
= 单次动作（短持，完成即释放）。
"""

from __future__ import annotations

import threading
import time
from typing import Dict, Optional

#: 默认租约 TTL（秒；与出厂 foreground grant / 会话池空闲 TTL 同一量级）
LEASE_TTL_SECONDS = 600.0

_lock = threading.RLock()
_lease: Dict[str, object] = {"owner": None, "expiresAt": None}
_clockFn = time.monotonic


def _now() -> float:
    return float(_clockFn())


def _expireLocked(now: float) -> Optional[str]:
    owner = _lease.get("owner")
    expires = _lease.get("expiresAt")
    if owner is not None and expires is not None and now >= float(expires):
        _lease["owner"] = None
        _lease["expiresAt"] = None
        return str(owner)
    return None


def acquireForegroundLease(
    ownerKey: str, ttlSeconds: Optional[float] = None
) -> Optional[str]:
    """领取前台输入租约：空闲→持有并返回 ownerKey；本持有者重入→放行并续期；
    他者持有→None。ownerKey 非空必填（空键按拒绝处理，防误占公共槽）。

    ttlSeconds=None 用默认 LEASE_TTL_SECONDS；<=0 表示不过期（人工接管显式持有）。
    """
    key = str(ownerKey or "")
    if not key:
        return None
    if ttlSeconds is None:
        ttl = LEASE_TTL_SECONDS
    else:
        try:
            ttl = float(ttlSeconds)
        except (TypeError, ValueError):
            ttl = LEASE_TTL_SECONDS
    now = _now()
    with _lock:
        _expireLocked(now)
        owner = _lease.get("owner")
        if owner is None or owner == key:
            _lease["owner"] = key
            _lease["expiresAt"] = (now + ttl) if ttl > 0 else None
            return key
        return None


def releaseForegroundLease(token: Optional[str]) -> None:
    """释放租约：仅本持有者 token 生效（防误清他人租约）。"""
    if token is None:
        return
    with _lock:
        if _lease.get("owner") == token:
            _lease["owner"] = None
            _lease["expiresAt"] = None


def forceRelease() -> Optional[str]:
    """强制剥夺当前持有者（C1-2 接管/释放的剥夺入口；归属校验在端点层）。

    RA-1：接管属控制面事件——被剥夺会话的观测帧代次递增（旧坐标不可信）。

    Returns:
        被剥夺的原 ownerKey（无持有者返回 None）。
    """
    now = _now()
    with _lock:
        _expireLocked(now)
        prev = _lease.get("owner")
        _lease["owner"] = None
        _lease["expiresAt"] = None
    if prev:
        try:
            from neurova.computer_use import frame_registry

            frame_registry.bumpEpoch(str(prev))
        except Exception:  # noqa: BLE001 - 帧代次失效失败不影响剥夺语义
            pass
    return str(prev) if prev else None


def currentOwner(now: Optional[float] = None) -> Optional[str]:
    """当前持有者（诊断/测试用）；过期持有者自动清理并返回 None。"""
    current = _now() if now is None else float(now)
    with _lock:
        _expireLocked(current)
        owner = _lease.get("owner")
        return str(owner) if owner else None


def remainingSeconds(now: Optional[float] = None) -> float:
    """当前租约剩余秒数（无租约/无过期 0.0；持久租约返回 -1 表示无期限）。"""
    current = _now() if now is None else float(now)
    with _lock:
        _expireLocked(current)
        owner = _lease.get("owner")
        if not owner:
            return 0.0
        expires = _lease.get("expiresAt")
        if expires is None:
            return -1.0
        return max(0.0, round(float(expires) - current, 3))


def resetForTest() -> None:
    """测试隔离：清空租约状态并恢复系统单调钟（生产勿调）。"""
    global _clockFn
    with _lock:
        _lease["owner"] = None
        _lease["expiresAt"] = None
        _clockFn = time.monotonic


def _setClockForTest(fn) -> None:
    """测试注入时钟（None=恢复系统单调钟；生产勿调）。"""
    global _clockFn
    _clockFn = fn if fn is not None else time.monotonic


__all__ = [
    "LEASE_TTL_SECONDS",
    "acquireForegroundLease",
    "releaseForegroundLease",
    "forceRelease",
    "currentOwner",
    "remainingSeconds",
    "resetForTest",
]
