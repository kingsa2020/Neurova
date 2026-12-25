# -*- coding: utf-8 -*-
"""远程高危工具操作幂等缓存（A2，reference_ag 加固批；RA-2 四态 + dirty + 在途 claim）。

动机：`executed="unknown"` 等不确定结果后，"不可盲目重试"此前只有声明面
（retryable=False / retry=never / stall 提醒），没有机制面——模型换措辞重发
同一操作（同 ID 或换 ID 同参）不会被"这单已受理过"兜住，非幂等动作存在双发
风险。本模块给高危工具一个可选的幂等通道：模型对"可能已发生副作用"的操作
生成稳定 `operation_id`，重入时按**业务四态 + dirty + 在途 claim** 判定：

- in_flight（在途占位，非终态）：同 ID 同参并发重入 → `operation_in_flight`
  （retry=retry，dirty=false）；
- acked：被控端/后端确认（action_result.effect=confirmed）→ 同 ID 同参回放缓存；
- delivered：已发出未确认（success=True 但无 confirmed 证据）→ 回放缓存；
- not_delivered：确认未送达（action_result=refused / executed=False / 预执行
  拦截）→ 同 ID 同参允许重做（重新 claim 为 in_flight）；
- indeterminate：结果不确定（side_effect_possible / executed="unknown" /
  outcome_unknown / 其余失败）→ dirty=true，拒同 ID 重试并提示先观察核验
  （`operation_indeterminate`，retry=reobserve）。

边界（R7 对比后的分工，不并存第二套"同一事实"）：
- `tool_call_journal` 管**同一请求调用 ID** 的重放/结果未知（进程/链路级，
  持久 SQLite，跨重启）；
- 本模块管**模型自报业务 operation_id** 的跨调用防双发（业务级，进程内有界
  LRU + TTL，重启即重置）。
两者的键段不同、消费层不同（journal 在 `executeWithJournal`，operation_id
在 `preflight/commit`），不得混成第二套"同一事实"。

纪律：
- **键段首段=租户**（`(tenantId, sessionKey, operationId)`）——缓存结果含命令
  输出/屏幕元数据，跨租户命中即数据越权；tenantId 由接入点现取传入，本模块
  不读请求上下文（保持纯函数可测）。
- 参数摘要口径与工具账本 `tool_call_journal.computeKey` 同源（canonical JSON
  sort_keys + default=str + sha256）。
- 进程内有界：LRU MAX_ENTRIES、TTL_SECONDS 过期即视为未执行（重启即重置，
  无"unknown 悬案"跨进程问题）。
- 覆盖面：仅高危工具（OPERATION_CACHED_TOOLS）；不携带 operation_id 的调用
  走原路径，存量行为逐字节不变（不改默认行为）。
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

#: 缓存有效期（秒；与帧权威"有界留存"同一条纪律）
TTL_SECONDS = 300

#: LRU 容量上限（超限淘汰最旧）
MAX_ENTRIES = 128

#: operation_id 形状守卫：字母/数字/点/下划线/连字符，1–64（防注入键与日志）
_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

#: 参与幂等的高危工具（计划 §2 A2 八件）
OPERATION_CACHED_TOOLS = frozenset(
    {
        "computer_click",
        "computer_key",
        "computer_type",
        "computer_scroll",
        "computer_drag",
        "computer_paste",
        "computer_shell",
        "computer_ssh_exec",
    }
)

#: 冲突拒绝的 route 口径（词表内值；shell 类命令通道，其余像素/键鼠类全局输入）
OPERATION_ROUTES: Dict[str, str] = {
    "computer_shell": "shell",
    "computer_ssh_exec": "shell",
}

#: 在途占位态（非终态；claim 成功后由 completeOperation 落终态）
PHASE_IN_FLIGHT = "in_flight"
#: 业务四态（终态）
PHASE_ACKED = "acked"
PHASE_DELIVERED = "delivered"
PHASE_NOT_DELIVERED = "not_delivered"
PHASE_INDETERMINATE = "indeterminate"
DELIVERY_STATES = frozenset(
    {PHASE_ACKED, PHASE_DELIVERED, PHASE_NOT_DELIVERED, PHASE_INDETERMINATE}
)


class OperationCacheError(ValueError):
    """operation_id 形状越界（构造期拒绝，不落缓存）。"""


_LOCK = threading.RLock()
_store: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_clockFn = time.monotonic


def paramsHash(toolName: str, params: Dict[str, Any]) -> str:
    """参数哈希（与工具账本 computeKey 同一条规范化口径）。"""
    try:
        canonical = json.dumps(params or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - 不可序列化参数退化为字符串化
        canonical = str(params)
    return hashlib.sha256(f"{toolName}\n{canonical}".encode("utf-8")).hexdigest()


def _validateOperationId(operationId: str) -> str:
    opId = str(operationId or "").strip()
    if not opId or not _OPERATION_ID_RE.match(opId):
        raise OperationCacheError(
            f"operation_id 形状越界: {operationId!r}（限 1-64 位字母/数字/._-）")
    return opId


def classifyResultPhase(result: Any) -> Tuple[str, bool]:
    """结果 → (终态 phase, dirty)。判别顺序：先不确定，再确认未送达，再成功档。"""
    if not isinstance(result, dict):
        return PHASE_INDETERMINATE, True
    actionResult = result.get("action_result")
    actionResult = actionResult if isinstance(actionResult, dict) else {}
    effect = actionResult.get("effect")
    code = str(result.get("code") or "")
    # 1) 结果不确定：可能已发生副作用（dirty 必须为真）
    if (
        result.get("side_effect_possible") is True
        or result.get("executed") == "unknown"
        or code == "tool_result_unknown"
        or effect == "outcome_unknown"
    ):
        return PHASE_INDETERMINATE, True
    # 2) 确认未送达（可同 ID 重做）
    if code in (
        "tool_call_cancelled",
        "tool_call_in_progress",
        "tool_call_terminal_owner_mismatch",
        "tool_call_id_missing",
    ):
        return PHASE_NOT_DELIVERED, False
    guardrail = result.get("guardrail")
    if (
        result.get("executed") is False
        or effect == "refused"
        or actionResult.get("action_sent") is False
        or result.get("action_sent") is False
        or result.get("needs_host_confirmation") is True
        or (isinstance(guardrail, dict) and guardrail.get("code"))
    ):
        return PHASE_NOT_DELIVERED, False
    # 3) 成功档：confirmed → acked；其余成功（已发出未确认）→ delivered
    if result.get("success") is True:
        if effect == "confirmed":
            return PHASE_ACKED, False
        return PHASE_DELIVERED, False
    # 4) 其余失败（无可判定未执行证据）：保守按不确定处理，防盲目重试
    return PHASE_INDETERMINATE, True


def _key(tenantId: str, sessionKey: str, opId: str) -> tuple:
    return (str(tenantId or ""), str(sessionKey or ""), opId)


def _expireLocked(key: tuple, now: float) -> Optional[Dict[str, Any]]:
    entry = _store.get(key)
    if entry is None:
        return None
    if now - float(entry.get("at") or 0.0) >= TTL_SECONDS:
        _store.pop(key, None)
        return None
    return entry


def claimOperation(
    tenantId: str, sessionKey: str, toolName: str, operationId: str, paramHash: str
) -> Dict[str, Any]:
    """业务幂等原子占位 + 重入判定（preflight 消费）。

    Returns:
        action="execute"：已占位为 in_flight，调用方执行后必须 complete/abort；
        action="replay"：同 ID 同参已 acked/delivered，回放缓存结果；
        action="refuse"：冲突/在途/不确定，直接返回拒绝结果。
    """
    opId = _validateOperationId(operationId)
    now = float(_clockFn())
    key = _key(tenantId, sessionKey, opId)
    hashStr = str(paramHash or "")
    with _LOCK:
        entry = _expireLocked(key, now)
        if entry is not None:
            if entry.get("hash") != hashStr:
                return {
                    "action": "refuse",
                    "phase": entry.get("phase") or "",
                    "dirty": False,
                    "conflict": True,
                    "result": _conflictResult(toolName, opId),
                }
            phase = entry.get("phase") or PHASE_DELIVERED
            if phase == PHASE_IN_FLIGHT:
                return {
                    "action": "refuse",
                    "phase": phase,
                    "dirty": False,
                    "conflict": False,
                    "result": _inFlightResult(toolName, opId),
                }
            if phase == PHASE_INDETERMINATE:
                return {
                    "action": "refuse",
                    "phase": phase,
                    "dirty": True,
                    "conflict": False,
                    "result": _indeterminateResult(toolName, opId),
                }
            if phase == PHASE_NOT_DELIVERED:
                entry.update(
                    {"at": now, "phase": PHASE_IN_FLIGHT, "dirty": False, "result": None}
                )
                _store.move_to_end(key)
                return {
                    "action": "execute",
                    "phase": PHASE_IN_FLIGHT,
                    "claimed": True,
                    "retried": True,
                }
            _store.move_to_end(key)
            return {
                "action": "replay",
                "phase": phase,
                "dirty": bool(entry.get("dirty")),
                "conflict": False,
                "result": dict(entry.get("result") or {}),
            }
        _store[key] = {
            "at": now,
            "hash": hashStr,
            "tool": str(toolName or ""),
            "phase": PHASE_IN_FLIGHT,
            "dirty": False,
            "result": None,
        }
        _store.move_to_end(key)
        while len(_store) > MAX_ENTRIES:
            _store.popitem(last=False)
        return {
            "action": "execute",
            "phase": PHASE_IN_FLIGHT,
            "claimed": True,
            "retried": False,
        }


def completeOperation(
    tenantId: str,
    sessionKey: str,
    toolName: str,
    operationId: str,
    paramHash: str,
    result: Any,
    *,
    phase: Optional[str] = None,
    dirty: Optional[bool] = None,
) -> Optional[Dict[str, Any]]:
    """在途占位落终态（commit/abort 消费）；同 ID 异参/未占位不覆盖。

    未显式给 phase 时按结果标记分类（classifyResultPhase）。
    """
    opId = _validateOperationId(operationId)
    if phase is not None and phase not in DELIVERY_STATES:
        raise OperationCacheError(f"phase 越界: {phase!r}（允许 {sorted(DELIVERY_STATES)}）")
    if phase is None:
        resolvedPhase, inferredDirty = classifyResultPhase(result)
    else:
        resolvedPhase, inferredDirty = str(phase), str(phase) == PHASE_INDETERMINATE
    finalDirty = inferredDirty if dirty is None else bool(dirty)
    now = float(_clockFn())
    key = _key(tenantId, sessionKey, opId)
    with _LOCK:
        entry = _store.get(key)
        if entry is None or entry.get("hash") != str(paramHash or ""):
            return None
        entry.update({
            "at": now,
            "phase": resolvedPhase,
            "dirty": finalDirty,
            "result": dict(result) if isinstance(result, dict) else {},
        })
        _store.move_to_end(key)
        return {"phase": resolvedPhase, "dirty": finalDirty}


def checkOperation(
    tenantId: str, sessionKey: str, toolName: str, operationId: str, paramHash: str
) -> Optional[Dict[str, Any]]:
    """只读重入判定（旧取数口，向后兼容；编排用 claimOperation 原子占位）。

    Returns:
        None＝未命中/not_delivered（照常执行）；{"result": ..., "conflict": bool}；
        在途/不确定按拒绝结果返回（conflict=True，调用方直接回出）。
    """
    opId = _validateOperationId(operationId)
    now = float(_clockFn())
    key = _key(tenantId, sessionKey, opId)
    with _LOCK:
        entry = _expireLocked(key, now)
        if entry is None:
            return None
        _store.move_to_end(key)
        if entry.get("hash") != str(paramHash or ""):
            return {"result": _conflictResult(toolName, opId), "conflict": True}
        phase = entry.get("phase") or PHASE_DELIVERED
        if phase == PHASE_NOT_DELIVERED:
            return None
        if phase == PHASE_IN_FLIGHT:
            return {
                "result": _inFlightResult(toolName, opId),
                "conflict": True,
                "phase": phase,
                "dirty": False,
            }
        if phase == PHASE_INDETERMINATE:
            return {
                "result": _indeterminateResult(toolName, opId),
                "conflict": True,
                "phase": phase,
                "dirty": True,
            }
        return {
            "result": dict(entry.get("result") or {}),
            "conflict": False,
            "phase": phase,
            "dirty": bool(entry.get("dirty")),
        }


def storeOperation(
    tenantId: str,
    sessionKey: str,
    operationId: str,
    paramHash: str,
    result: Dict[str, Any],
    *,
    phase: Optional[str] = None,
    dirty: Optional[bool] = None,
) -> None:
    """执行结果入缓存（旧取数口；未给 phase 时按结果标记分类落终态）。"""
    opId = _validateOperationId(operationId)
    if phase is not None and phase not in DELIVERY_STATES:
        raise OperationCacheError(f"phase 越界: {phase!r}（允许 {sorted(DELIVERY_STATES)}）")
    if phase is None:
        resolvedPhase, inferredDirty = classifyResultPhase(result)
    else:
        resolvedPhase, inferredDirty = str(phase), str(phase) == PHASE_INDETERMINATE
    finalDirty = inferredDirty if dirty is None else bool(dirty)
    now = float(_clockFn())
    key = _key(tenantId, sessionKey, opId)
    with _LOCK:
        _store[key] = {
            "at": now,
            "hash": str(paramHash or ""),
            "tool": "",
            "phase": resolvedPhase,
            "dirty": finalDirty,
            "result": dict(result or {}) if isinstance(result, dict) else {},
        }
        _store.move_to_end(key)
        while len(_store) > MAX_ENTRIES:
            _store.popitem(last=False)


def _routeFor(toolName: str) -> str:
    return OPERATION_ROUTES.get(str(toolName or "")) or "shell"


def _conflictResult(toolName: str, operationId: str) -> Dict[str, Any]:
    """同 ID 异参拒绝：operation_conflict（retry=never，词表守卫咬合）。"""
    from neurova.computer_use import action_result as ar

    refused = ar.refused(_routeFor(toolName), "operation_conflict")
    return {
        "success": False,
        "error": (
            f"操作 ID {operationId!r} 已被不同参数的操作占用（幂等冲突）："
            f"同一 operation_id 必须绑定同一组参数；请改用新 operation_id 或先观察核验"
        ),
        "refusal_code": "operation_conflict",
        "retry": "never",
        "action_result": refused,
    }


def _inFlightResult(toolName: str, operationId: str) -> Dict[str, Any]:
    """同 ID 同参在途重入拒绝：operation_in_flight（retryable，dirty=false）。"""
    from neurova.computer_use import action_result as ar

    refused = ar.refused(_routeFor(toolName), "operation_in_flight")
    return {
        "success": False,
        "error": (
            f"操作 ID {operationId!r} 仍在执行中（在途占位）：同一操作不可并发重入；"
            f"请等待其完成，或先用观察工具核验状态"
        ),
        "refusal_code": "operation_in_flight",
        "retry": "retry",
        "retryable": True,
        "dirty": False,
        "action_result": refused,
    }


def _indeterminateResult(toolName: str, operationId: str) -> Dict[str, Any]:
    """上次结果不确定（dirty）：拒同 ID 重试，要求先观察核验。"""
    from neurova.computer_use import action_result as ar

    refused = ar.refused(_routeFor(toolName), "operation_indeterminate")
    return {
        "success": False,
        "error": (
            f"操作 ID {operationId!r} 上次执行结果不确定（可能已发生副作用，dirty=true）："
            f"请先观察核验实际状态，勿用同一 ID 重试；确认未发生后再以新 ID 操作"
        ),
        "refusal_code": "operation_indeterminate",
        "retry": "reobserve",
        "dirty": True,
        "action_result": refused,
    }


def resetForTest() -> None:
    """测试隔离：清空全部缓存状态（生产勿调）。"""
    with _LOCK:
        _store.clear()


def _setClockForTest(fn) -> None:
    """测试注入时钟（None=恢复系统单调钟；生产勿调）。"""
    global _clockFn
    _clockFn = fn if fn is not None else time.monotonic


__all__ = [
    "TTL_SECONDS",
    "MAX_ENTRIES",
    "OPERATION_CACHED_TOOLS",
    "PHASE_IN_FLIGHT",
    "PHASE_ACKED",
    "PHASE_DELIVERED",
    "PHASE_NOT_DELIVERED",
    "PHASE_INDETERMINATE",
    "DELIVERY_STATES",
    "OperationCacheError",
    "paramsHash",
    "classifyResultPhase",
    "claimOperation",
    "completeOperation",
    "checkOperation",
    "storeOperation",
    "resetForTest",
    "_setClockForTest",
]
