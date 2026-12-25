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
- 空闲→持有；本持有者重入→放行；他者持有→None（调用方转 controller_busy，
  retry=never）；
- 释放仅本持有者 token 生效（防误清他人租约）。

线程安全：threading.RLock；工具路径经 desktop 车道串行，REST 路径持锁窗口
= 单次动作（短持，完成即释放）。
"""

from __future__ import annotations

import threading
from typing import Dict, Optional

_lock = threading.RLock()
_lease: Dict[str, Optional[str]] = {"owner": None}


def acquireForegroundLease(ownerKey: str) -> Optional[str]:
    """领取前台输入租约：空闲→持有并返回 ownerKey；本持有者重入→放行；
    他者持有→None。ownerKey 非空必填（空键按拒绝处理，防误占公共槽）。"""
    key = str(ownerKey or "")
    if not key:
        return None
    with _lock:
        owner = _lease["owner"]
        if owner is None or owner == key:
            _lease["owner"] = key
            return key
        return None


def releaseForegroundLease(token: Optional[str]) -> None:
    """释放租约：仅本持有者 token 生效（防误清他人租约）。"""
    if token is None:
        return
    with _lock:
        if _lease["owner"] == token:
            _lease["owner"] = None


def forceRelease() -> Optional[str]:
    """强制剥夺当前持有者（C1-2 接管/释放的剥夺入口；归属校验在端点层）。

    RA-1：接管属控制面事件——被剥夺会话的观测帧代次递增（旧坐标不可信）。

    Returns:
        被剥夺的原 ownerKey（无持有者返回 None）。
    """
    with _lock:
        prev = _lease["owner"]
        _lease["owner"] = None
    if prev:
        try:
            from neurova.computer_use import frame_registry

            frame_registry.bumpEpoch(prev)
        except Exception:  # noqa: BLE001 - 帧代次失效失败不影响剥夺语义
            pass
    return prev


def currentOwner() -> Optional[str]:
    """当前持有者（诊断/测试用）。"""
    with _lock:
        return _lease["owner"]


def resetForTest() -> None:
    """测试隔离：清空租约状态（生产勿调）。"""
    with _lock:
        _lease["owner"] = None


__all__ = [
    "acquireForegroundLease",
    "releaseForegroundLease",
    "forceRelease",
    "currentOwner",
    "resetForTest",
]
