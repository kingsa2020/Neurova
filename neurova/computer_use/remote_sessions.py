# -*- coding: utf-8 -*-
"""远程桌面会话显式寻址（P1-2）：open/list/select/clear/close 的进程内注册表。

本仓原有的远程平面只有 ContextVar 绑定（`bind_remote_desktop`），agent 无法
点名多台会话。本模块把池领用的 RemoteComputerUseManager 注册成显式 session_id，
工具层用 select/clear 切换绑定；CUA 工具仍读同一个 ContextVar，不改每个工具签名。

- 归属：session 记录 user_id；list/select/close 只允许同 user（无身份用 default）。
- 生命周期：open 从默认会话池 claim；close 解绑（若是当前绑定）并 release 回池。
- 不新建第二套远程执行面：manager/client 仍是 guest-agent 那套。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)


class RemoteSessionError(RuntimeError):
    """远程会话操作失败（code 供工具结果判读）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


_lock = threading.RLock()
_sessions: Dict[str, Dict[str, Any]] = {}


def _ownerKey(user_id: Optional[str]) -> str:
    return str(user_id or "default")


def openSession(user_id: Optional[str]) -> Dict[str, Any]:
    """从默认会话池领用一台来宾桌面并注册（不自动绑定，由调用方 select）。"""
    from neurova.computer_use import remote_backend
    from neurova.computer_use.session_pool import get_default_desktop_pool
    from neurova.guest_agent.client import GuestAgentClient

    pool = get_default_desktop_pool()
    if pool is None:
        raise RemoteSessionError(
            "desktop_provider_not_configured",
            "未配置远程桌面提供方（NEUROVA_DESKTOP_PROVIDER=rdp|sandbox 或设置 advanced.desktop_provider）",
        )
    owner = _ownerKey(user_id)
    try:
        session = pool.claim(owner)
    except Exception as exc:  # noqa: BLE001 - 提供方拉起失败如实上抛精确码
        from neurova.computer_use.session_pool import SessionIdConflictError

        if isinstance(exc, SessionIdConflictError):
            sid = str(getattr(exc, "session_id", "") or "")
            with _lock:
                existing = _sessions.get(sid)
            if existing is not None:
                try:
                    existing["client"].close()
                except Exception:  # noqa: BLE001
                    logger.debug("旧远程会话 client 关闭失败", exc_info=True)
                with _lock:
                    _sessions.pop(sid, None)
                pool.discard(sid)
            raise RemoteSessionError(
                "session_conflict", f"远程会话 ID 冲突（旧会话已关闭）: {exc}"
            ) from exc
        raise RemoteSessionError(
            "desktop_provider_unavailable", f"桌面会话提供方不可用: {exc}"
        ) from exc
    sid = str(session.session_id)
    with _lock:
        existing = _sessions.get(sid)
    if existing is not None:
        try:
            existing["client"].close()
        except Exception:  # noqa: BLE001
            logger.debug("旧远程会话 client 关闭失败", exc_info=True)
        with _lock:
            _sessions.pop(sid, None)
        pool.discard(sid)
        raise RemoteSessionError("session_conflict", f"远程会话 ID 冲突（旧会话已关闭）: {sid}")
    try:
        client = GuestAgentClient(
            session.base_url,
            token=session.token,
            ownerId=owner,
            tenantId=remote_backend._tenantForOwner(owner),
        )
        manager = remote_backend.RemoteComputerUseManager(
            client, session_id=session.session_id
        )
    except Exception:
        pool.discard(sid)
        raise
    record = {
        "session_id": str(session.session_id),
        "user_id": owner,
        "base_url": str(session.base_url),
        "created_at": float(session.created_at or time.time()),
        "manager": manager,
        "pool": pool,
        "client": client,
    }
    with _lock:
        _sessions[record["session_id"]] = record
    return _public(record)


def listSessions(user_id: Optional[str]) -> List[Dict[str, Any]]:
    owner = _ownerKey(user_id)
    with _lock:
        return [_public(record) for record in _sessions.values() if record["user_id"] == owner]


def getSession(session_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    owner = _ownerKey(user_id)
    with _lock:
        record = _sessions.get(str(session_id or ""))
    if record is None:
        raise RemoteSessionError("session_not_found", f"远程会话不存在: {session_id!r}")
    if record["user_id"] != owner:
        raise RemoteSessionError("permission_required", "无权访问该远程会话")
    return record


def selectSession(session_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """把指定会话绑定为当前上下文的活动远程桌面（后续 CUA 工具自动路由）。"""
    record = getSession(session_id, user_id)
    from neurova.computer_use import bind_remote_desktop

    bind_remote_desktop(record["manager"])
    return _public(record)


def clearBinding() -> None:
    """解除当前上下文的远程绑定（回到本机桌面）。"""
    from neurova.computer_use import bind_remote_desktop

    bind_remote_desktop(None)


def closeSession(session_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """关闭并释放会话；若它是当前绑定则先解绑（避免悬空 manager）。"""
    record = getSession(session_id, user_id)
    from neurova.computer_use import get_active_remote_desktop

    if get_active_remote_desktop() is record["manager"]:
        clearBinding()
    with _lock:
        _sessions.pop(record["session_id"], None)
    try:
        record["client"].close()
    except Exception:  # noqa: BLE001 - 关闭失败不阻断归还
        logger.debug("远程会话 client 关闭失败", exc_info=True)
    try:
        record["pool"].release(record["session_id"])
    except Exception:  # noqa: BLE001
        logger.debug("远程会话归还池失败", exc_info=True)
    return {"session_id": record["session_id"], "closed": True}


def resetForTest() -> None:
    with _lock:
        _sessions.clear()


def _public(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "session_id": record["session_id"],
        "user_id": record["user_id"],
        "base_url": record["base_url"],
        "created_at": record["created_at"],
    }
