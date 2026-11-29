# -*- coding: utf-8 -*-
"""远程高危工具操作幂等缓存（A2，reference_ag 加固批）。

动机：`executed="unknown"` 等不确定结果后，"不可盲目重试"此前只有声明面
（retryable=False / retry=never / stall 提醒），没有机制面——模型换措辞重发
同一操作（同 ID 或换 ID 同参）不会被"这单已受理过"兜住，非幂等动作存在双发
风险。本模块给高危工具一个可选的幂等通道：模型对"可能已发生副作用"的操作
生成稳定 `operation_id`，重入时同 ID 同参直接返回缓存结果（`cached=true`），
同 ID 异参拒绝（`operation_conflict`，retry=never）。

纪律：
- **键段首段=租户**（`(tenantId, sessionKey, operationId)`）——缓存结果含命令
  输出/屏幕元数据，跨租户命中即数据越权；tenantId 由接入点现取传入，本模块
  不读请求上下文（保持纯函数可测）。
- 参数哈希口径与工具账本 `tool_call_journal.computeKey` 同源（canonical JSON
  sort_keys + default=str + sha256）。
- 进程内有界：LRU MAX_ENTRIES、TTL_SECONDS 过期即视为未执行（重启即重置，
  无"unknown 悬案"跨进程问题）。
- 覆盖面：仅高危工具（OPERATION_CACHED_TOOLS）；不携带 operation_id 的调用
  走原路径，存量行为逐字节不变。
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Optional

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


def checkOperation(
    tenantId: str, sessionKey: str, toolName: str, operationId: str, paramHash: str
) -> Optional[Dict[str, Any]]:
    """幂等重入判定。

    Returns:
        None＝未命中（照常执行）；{"result": <缓存结果>, "conflict": False}＝
        同 ID 同参命中（调用方挂 cached=True 直接返回）；
        {"result": <operation_conflict 拒绝>, "conflict": True}＝同 ID 异参
        （调用方直接返回拒绝，不再执行）。
    """
    opId = _validateOperationId(operationId)
    now = _clockFn()
    key = (str(tenantId or ""), str(sessionKey or ""), opId)
    with _LOCK:
        entry = _store.get(key)
        if entry is None:
            return None
        if now - entry["at"] >= TTL_SECONDS:
            _store.pop(key, None)
            return None
        _store.move_to_end(key)
        if entry["hash"] == str(paramHash or ""):
            return {"result": dict(entry["result"]), "conflict": False}
        return {"result": _conflictResult(toolName, opId), "conflict": True}


def storeOperation(
    tenantId: str, sessionKey: str, operationId: str, paramHash: str, result: Dict[str, Any]
) -> None:
    """执行结果入缓存（成功与失败都入——unknown/失败语义同样要防双发）。"""
    opId = _validateOperationId(operationId)
    key = (str(tenantId or ""), str(sessionKey or ""), opId)
    with _LOCK:
        _store[key] = {"at": _clockFn(), "hash": str(paramHash or ""), "result": dict(result or {})}
        _store.move_to_end(key)
        while len(_store) > MAX_ENTRIES:
            _store.popitem(last=False)


def _conflictResult(toolName: str, operationId: str) -> Dict[str, Any]:
    """同 ID 异参拒绝：operation_conflict（retry=never，词表守卫咬合）。"""
    from neurova.computer_use import action_result as ar

    route = OPERATION_ROUTES.get(str(toolName or "")) or "shell"
    refused = ar.refused(route, "operation_conflict")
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
    "OperationCacheError",
    "paramsHash",
    "checkOperation",
    "storeOperation",
    "resetForTest",
    "_setClockForTest",
]
