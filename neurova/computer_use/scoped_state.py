# -*- coding: utf-8 -*-
"""会话作用域类型（A4）——新增状态一律 `(tenantId, sessionKey)` 必填，杜绝漏租户。

`SessionScope` 由类型构造校验（两字段非空），`frame_cache` / `TurnComputerState`
等新状态只接受该类型、不接受裸字符串或 tuple。身份读取单源：
`auth.user_group_model.currentUserTenantId()` + `core.turn_context.get_turn_session_id()`；
任一缺失时 `currentSessionScope()` 返回 None（调用方按 fail-closed 跳过缓存，不落默认桶）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

__all__ = ["SessionScope", "currentSessionScope"]


@dataclass(frozen=True)
class SessionScope:
    """会话作用域：租户 + 会话键，两项必填且非空。"""

    tenantId: str
    sessionKey: str

    def __post_init__(self) -> None:
        tenant = self.tenantId.strip() if isinstance(self.tenantId, str) else ""
        session = self.sessionKey.strip() if isinstance(self.sessionKey, str) else ""
        if not tenant or not session:
            raise ValueError("SessionScope 需要非空 tenantId 与 sessionKey")
        if tenant != self.tenantId:
            object.__setattr__(self, "tenantId", tenant)
        if session != self.sessionKey:
            object.__setattr__(self, "sessionKey", session)

    def asKey(self) -> Tuple[str, str]:
        return (self.tenantId, self.sessionKey)


def currentSessionScope() -> Optional[SessionScope]:
    """当前请求的 SessionScope；身份缺任一段返回 None（不猜、不落默认桶）。"""
    tenant = ""
    try:
        from neurova.auth.user_group_model import currentUserTenantId

        tenant = str(currentUserTenantId() or "").strip()
    except Exception:  # noqa: BLE001 - 身份不可读按缺失
        tenant = ""
    session = ""
    try:
        from neurova.core.turn_context import get_turn_session_id

        session = str(get_turn_session_id() or "").strip()
    except Exception:  # noqa: BLE001
        session = ""
    if not tenant or not session:
        return None
    return SessionScope(tenant, session)
