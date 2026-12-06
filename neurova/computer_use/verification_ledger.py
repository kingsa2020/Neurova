# -*- coding: utf-8 -*-
"""未核实动作索引（J7）——会话级有界账本，跨动作/压缩提醒完成前核验。

只记录 effect in (unverifiable, suspected_noop, outcome_unknown) 的动作；
不提升为 verified/failure，不自动重试，不替代 computer_verify 的判据。
键=(tenant, session)；条目有界（64），按 action_id 去重（无 id 时按
tool+target 折叠），computer_verify(allPassed, resolves=[...]) 显式清账。
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Tuple

__all__ = [
    "UNVERIFIED_EFFECTS",
    "MAX_ENTRIES",
    "record",
    "listEntries",
    "count",
    "resolveActions",
    "resetForTest",
]

UNVERIFIED_EFFECTS = frozenset({"unverifiable", "suspected_noop", "outcome_unknown"})
MAX_ENTRIES = 64
_TTL_SECONDS = 1800.0

_LOCK = threading.RLock()
_ENTRIES: "OrderedDict[Tuple[str, str, str], Dict[str, Any]]" = OrderedDict()
_CLOCK = time.monotonic


def _key(tenantId: Any, sessionKey: Any) -> Tuple[str, str]:
    return (str(tenantId or ""), str(sessionKey or ""))


def _purgeExpired(now: float) -> None:
    for key in list(_ENTRIES):
        if now - float(_ENTRIES[key].get("ts") or 0.0) > _TTL_SECONDS:
            _ENTRIES.pop(key, None)


def record(
    tenantId: str,
    sessionKey: str,
    *,
    tool: str,
    actionResult: Dict[str, Any],
    actionId: str = "",
    target: str = "",
) -> Dict[str, Any]:
    """记录一条未核实动作；effect 不在白名单时忽略（返回空 dict）。"""
    effect = str((actionResult or {}).get("effect") or "")
    if effect not in UNVERIFIED_EFFECTS:
        return {}
    tenant, session = _key(tenantId, sessionKey)
    if not session:
        return {}
    actionId = str(actionId or "").strip()
    keyId = actionId or f"{tool}:{effect}:{target}"[:240]
    key = (tenant, session, keyId)
    now = _CLOCK()
    entry = {
        "action_id": actionId,
        "tool": str(tool or ""),
        "effect": effect,
        "route": str((actionResult or {}).get("route") or ""),
        "delivery": str((actionResult or {}).get("delivery") or ""),
        "target": str(target or "")[:240],
        "ts": now,
    }
    with _LOCK:
        _purgeExpired(now)
        _ENTRIES.pop(key, None)
        _ENTRIES[key] = entry
        while len(_ENTRIES) > MAX_ENTRIES:
            _ENTRIES.popitem(last=False)
    return dict(entry)


def listEntries(
    tenantId: str, sessionKey: str, limit: int = 20
) -> List[Dict[str, Any]]:
    tenant, session = _key(tenantId, sessionKey)
    now = _CLOCK()
    with _LOCK:
        _purgeExpired(now)
        rows = [
            {**dict(entry), "key": keyId}
            for (t, s, keyId), entry in _ENTRIES.items()
            if t == tenant and s == session
        ]
    rows.sort(key=lambda item: float(item.get("ts") or 0.0), reverse=True)
    return rows[: max(1, int(limit))]


def count(tenantId: str, sessionKey: str) -> int:
    tenant, session = _key(tenantId, sessionKey)
    now = _CLOCK()
    with _LOCK:
        _purgeExpired(now)
        return sum(1 for (t, s, _) in _ENTRIES if t == tenant and s == session)


def resolveActions(
    tenantId: str, sessionKey: str, actionIds: List[str]
) -> List[str]:
    """清除指定 action_id 的未核实条目；返回实际清除的 id。"""
    tenant, session = _key(tenantId, sessionKey)
    wanted = {str(item) for item in actionIds or [] if str(item)}
    resolved: List[str] = []
    with _LOCK:
        for key in list(_ENTRIES):
            t, s, keyId = key
            if t != tenant or s != session:
                continue
            entry = _ENTRIES[key]
            if keyId in wanted or str(entry.get("action_id") or "") in wanted:
                _ENTRIES.pop(key, None)
                resolved.append(str(entry.get("action_id") or keyId))
    return resolved


def resetForTest() -> None:
    with _LOCK:
        _ENTRIES.clear()
