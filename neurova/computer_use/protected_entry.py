# -*- coding: utf-8 -*-
"""受保护输入框输入门（AS-2）——打码防读，本模块防写。

在文本/按键/粘贴/赋值动作派发前读取聚焦控件的原生口令证据：
- Windows UIA：`IsPassword`（`UiautomationBackend.getFocusedEntry`）；
- macOS/Linux：`AccessibilityBackendBase.getFocusedEntry` 复用 `elementIsPassword`。

一旦观察到受保护控件，按 (tenant, session) 记住保护；后续若原生证据不可读
（None）保持保护不放行，只被**时间戳不早于保护观察**的 Clear 证据解除。
显式审批重放（`runtime_policy.is_gate_bypassed()`）是唯一批准的写入路径，
模型无法自行设置该标记。无原生证据且未记住保护时如实按未保护处理（非 Windows
平台 gap 登记在台账）。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional, Tuple

__all__ = [
    "PROTECTED_INPUT_TOOLS",
    "readFocusedEntryEvidence",
    "resolveProtection",
    "checkProtectedEntry",
    "resetForTest",
]

PROTECTED_INPUT_TOOLS = frozenset(
    {"computer_type", "computer_paste", "computer_key", "computer_set_value"}
)

_LOCK = threading.RLock()
_STATE: Dict[Tuple[str, str], Dict[str, Any]] = {}


def _key(tenantId: Any, sessionKey: Any) -> Tuple[str, str]:
    return (str(tenantId or ""), str(sessionKey or ""))


def _now() -> float:
    return time.time()


def _normalizeEvidence(raw: Any, now: float) -> Optional[Dict[str, Any]]:
    if isinstance(raw, bool):
        return {"protected": raw, "observedAt": float(now), "role": "", "name": ""}
    if not isinstance(raw, dict):
        return None
    protected = raw.get("protected")
    if protected is None:
        protected = raw.get("is_password")
    if protected is None:
        return None
    observedAt = raw.get("observedAt")
    try:
        observedAtValue = float(observedAt) if observedAt is not None else float(now)
    except (TypeError, ValueError):
        observedAtValue = float(now)
    return {
        "protected": bool(protected),
        "observedAt": observedAtValue,
        "role": str(raw.get("role") or ""),
        "name": str(raw.get("name") or ""),
    }


def readFocusedEntryEvidence(
    backend: Any = None, now: Optional[float] = None
) -> Optional[Dict[str, Any]]:
    """读取聚焦控件原生口令证据；后端不可用/无证据返回 None（未知，不伪造 Clear）。"""
    current = _now() if now is None else float(now)
    try:
        if backend is None:
            from neurova.computer_use.desktop_uia import get_desktop_uia_manager

            manager = get_desktop_uia_manager()
            backend = getattr(manager, "_backend", None)
        if backend is None:
            return None
        getter = getattr(backend, "getFocusedEntry", None)
        if callable(getter):
            raw = getter()
            return _normalizeEvidence(raw, current)
        legacy = getattr(backend, "get_focused_editable", None)
        if callable(legacy):
            element = legacy()
            if not isinstance(element, dict):
                return None
            from neurova.computer_use.accessibility_base import elementIsPassword

            return _normalizeEvidence(
                {
                    "protected": elementIsPassword(element),
                    "role": element.get("role"),
                    "name": element.get("name"),
                },
                current,
            )
        return None
    except Exception:  # noqa: BLE001 - 原生读取失败按未知证据（不伪造成 Clear）
        return None


def resolveProtection(
    previous: Optional[Dict[str, Any]],
    evidence: Optional[Dict[str, Any]],
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """保护状态机：Clear 只在观察时间不早于保护观察时解除；None 证据保留记忆。"""
    current = _now() if now is None else float(now)
    if evidence is None:
        return dict(previous) if isinstance(previous, dict) and previous.get("protected") else None
    normalized = _normalizeEvidence(evidence, current)
    if normalized is None:
        return dict(previous) if isinstance(previous, dict) and previous.get("protected") else None
    if normalized["protected"]:
        return {
            "protected": True,
            "observedAt": normalized["observedAt"],
            "role": normalized["role"],
            "name": normalized["name"],
        }
    if isinstance(previous, dict) and previous.get("protected"):
        previousAt = float(previous.get("observedAt") or 0.0)
        if normalized["observedAt"] < previousAt:
            return dict(previous)  # 陈旧 Clear 证据不得解除保护
    return None


def checkProtectedEntry(
    toolName: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    tenantId: str = "",
    sessionKey: str = "",
    backend: Any = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """输入门裁决：None=放行，dict=精确拒绝（code=protected_entry）。"""
    if str(toolName or "") not in PROTECTED_INPUT_TOOLS:
        return None
    try:
        from neurova.computer_use import runtime_policy

        if runtime_policy.is_gate_bypassed():
            return None  # 显式审批重放路径（skip_governance 铸造，模型不可设置）
    except Exception:  # noqa: BLE001 - 旁路状态不可读时按未批准
        pass
    current = _now() if now is None else float(now)
    tenant = str(tenantId or "")
    session = str(sessionKey or "")
    if not tenant or not session:
        try:
            if not tenant:
                from neurova.auth.user_group_model import currentUserTenantId

                tenant = str(currentUserTenantId() or "")
            if not session:
                from neurova.core.turn_context import get_turn_session_id

                session = str(get_turn_session_id() or "")
        except Exception:  # noqa: BLE001 - 上下文缺失按空键记录
            pass
    key = _key(tenant, session)
    evidence = readFocusedEntryEvidence(backend=backend, now=current)
    with _LOCK:
        previous = _STATE.get(key)
        resolved = resolveProtection(previous, evidence, current)
        if resolved and resolved.get("protected"):
            _STATE[key] = resolved
        else:
            _STATE.pop(key, None)
    if not resolved or not resolved.get("protected"):
        return None
    return {
        "code": "protected_entry",
        "message": (
            "当前焦点为受保护输入框（口令/安全控件）：禁止 Agent 直接键入/粘贴/按键/赋值；"
            "请由用户在本地输入，或经审批重放（显式批准路径）后再执行"
        ),
        "entry": {
            "role": resolved.get("role") or "",
            "name": resolved.get("name") or "",
            "observed_at": resolved.get("observedAt"),
        },
    }


def resetForTest() -> None:
    with _LOCK:
        _STATE.clear()
