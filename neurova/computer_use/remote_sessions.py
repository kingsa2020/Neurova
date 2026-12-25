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

import os
import threading
import time
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: §3.3-14 空闲回收：默认 1h（env NEUROVA_REMOTE_SESSION_TTL_S 可覆写，非正值回退默认）
REMOTE_SESSION_TTL_SECONDS = 3600.0
_TTL_ENV = "NEUROVA_REMOTE_SESSION_TTL_S"


class RemoteSessionError(RuntimeError):
    """远程会话操作失败（code 供工具结果判读）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


_lock = threading.RLock()
_sessions: Dict[str, Dict[str, Any]] = {}
_clockFn = time.time


def _now() -> float:
    return float(_clockFn())


def _ttlSeconds() -> float:
    raw = os.environ.get(_TTL_ENV, "").strip()
    if not raw:
        return REMOTE_SESSION_TTL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return REMOTE_SESSION_TTL_SECONDS
    return value if value > 0 else REMOTE_SESSION_TTL_SECONDS


def _setClockForTest(fn) -> None:
    global _clockFn
    _clockFn = fn if fn is not None else time.time


def reapExpired(now: Optional[float] = None) -> int:
    """回收空闲超 TTL 的远程会话（解绑若为活动、关闭 client、归还池）。"""
    current = _now() if now is None else float(now)
    ttl = _ttlSeconds()
    expired: List[Dict[str, Any]] = []
    with _lock:
        for sid, record in list(_sessions.items()):
            last = record.get("last_used")
            if last is None:
                last = record.get("created_at") or 0.0
            if current - float(last or 0.0) >= ttl:
                expired.append(_sessions.pop(sid))
    for record in expired:
        sid = str(record.get("session_id") or "")
        try:
            from neurova.computer_use import get_active_remote_desktop

            if get_active_remote_desktop() is record.get("manager"):
                clearBinding()
        except Exception:  # noqa: BLE001 - 解绑失败不影响回收
            logger.debug("过期远程会话解绑失败（忽略）", exc_info=True)
        try:
            record["client"].close()
        except Exception:  # noqa: BLE001
            logger.debug("过期远程会话 client 关闭失败", exc_info=True)
        try:
            record["pool"].release(sid)
        except Exception:  # noqa: BLE001
            logger.debug("过期远程会话归还池失败", exc_info=True)
    return len(expired)


def _ownerKey(user_id: Optional[str]) -> str:
    return str(user_id or "default")


def openSession(user_id: Optional[str]) -> Dict[str, Any]:
    """从默认会话池领用一台来宾桌面并注册（不自动绑定，由调用方 select）。"""
    reapExpired()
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
    capabilitiesInfo: Dict[str, Any] = {}

    def _applyCapabilities(raw: Any) -> None:
        nonlocal capabilitiesInfo
        if isinstance(raw, dict) and raw.get("success") is not False:
            capabilitiesInfo = raw
            with _lock:
                rec = _sessions.get(str(session.session_id))
                if rec is not None:
                    rec["capabilities"] = raw.get("scopes") if isinstance(
                        raw.get("scopes"), dict) else {}
                    rec["missing_permissions_hint"] = list(
                        raw.get("missing_permissions_hint") or []
                    )

    getter = getattr(client, "capabilities", None)
    isRealGuestClient = type(client).__module__.startswith("neurova.guest_agent.client")
    if callable(getter):
        if isRealGuestClient:
            # 真实来宾探测放到后台线程并只等 0.2s：可达时同步拿到广告，
            # 不可达/DNS 慢时绝不阻塞会话注册（性能优先，稍后自动回填）。
            def _probe() -> None:
                try:
                    try:
                        raw = getter(timeout=2.0)
                    except TypeError:
                        raw = getter()
                    _applyCapabilities(raw)
                except Exception:  # noqa: BLE001
                    pass

            probeThread = threading.Thread(target=_probe, daemon=True)
            probeThread.start()
            probeThread.join(0.2)
        else:
            try:
                try:
                    raw = getter(timeout=0.5)
                except TypeError:
                    raw = getter()
                _applyCapabilities(raw)
            except Exception:  # noqa: BLE001
                logger.debug("远程会话能力广告读取失败（按空项继续）", exc_info=True)
    record = {
        "session_id": str(session.session_id),
        "user_id": owner,
        "base_url": str(session.base_url),
        "created_at": float(session.created_at or _now()),
        "last_used": _now(),
        "manager": manager,
        "pool": pool,
        "client": client,
        "capabilities": capabilitiesInfo.get("scopes") if isinstance(
            capabilitiesInfo.get("scopes"), dict) else {},
        "missing_permissions_hint": list(
            capabilitiesInfo.get("missing_permissions_hint") or []
        ),
    }
    with _lock:
        _sessions[record["session_id"]] = record
    return _public(record)


def listSessions(user_id: Optional[str]) -> List[Dict[str, Any]]:
    reapExpired()
    owner = _ownerKey(user_id)
    with _lock:
        return [_public(record) for record in _sessions.values() if record["user_id"] == owner]


def getSession(session_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    reapExpired()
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
    with _lock:
        record["last_used"] = _now()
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
    global _clockFn
    with _lock:
        _sessions.clear()
        _clockFn = time.time


def _public(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "session_id": record["session_id"],
        "user_id": record["user_id"],
        "base_url": record["base_url"],
        "created_at": record["created_at"],
        "capabilities": dict(record.get("capabilities") or {}),
        "missing_permissions_hint": list(record.get("missing_permissions_hint") or []),
    }
