# -*- coding: utf-8 -*-
"""B2 轮级电脑任务状态装配（轻量护栏；无新账本/无新摘要器/无持久化）。

在 `computer_fast` 结果顶层附紧凑 `state`：
`{remaining_fast_calls, remaining_steps, unverified_actions, stall, last_effect, repeated_failure}`

- `remaining_*`：按 `fast_batch` 单源上限扣减本轮 `TurnComputerState.fastCalls/fastSteps`；
- `unverified_actions`：读既有 `verification_ledger` 计数（不新建账本，会话键与
  `computer_status`/`computer_verify` 对齐）；
- `stall`：读既有 `stall_guard` 只读快照（不触发观测、不二次截图）；
- `last_effect`：本批最弱档（`batch_effect`）；
- `repeated_failure`：读既有 retry 门抑制登记（优先）或最近 `tool_call_journal`
  同工具失败终态条数，并把本次失败计入（同参失败第 2 次达阈值）；
- 阈值（`fast_batch` 单源）触发时在 `next_hint` 追加确定性文案；需要时交给
  `fast_decider` 补充有界建议（只改 `next_hint`，不覆盖 `action_result`）；
- 只读观察工具调用经 `noteComputerTool` 累加 `consecutiveLookOnly`，动作调用清零；
- 回滚：`NEUROVA_CU_TASK_STATE=off` 不附 `state`/不产生阈值文案。
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

from neurova.computer_use import fast_batch

__all__ = [
    "TASK_STATE_ENV",
    "taskStateEnabled",
    "bindTurnComputerState",
    "noteComputerTool",
    "attachTaskState",
    "stateSummary",
]

TASK_STATE_ENV = "NEUROVA_CU_TASK_STATE"

#: 只读但不属于"看画面/看树"的元信息工具：不计入只看不做连击（避免调用
#: computer_status / 历史查询自增计数）。其余只读 computer_* 由声明面读取。
_META_READ_ONLY = frozenset(
    {
        "computer_status",
        "computer_action_status",
        "computer_history",
        "computer_failure_memory",
        "computer_remote_clear",
        "computer_remote_close",
        "computer_remote_list",
        "computer_remote_open",
        "computer_remote_select",
        "computer_record_workflow",
    }
)


def taskStateEnabled() -> bool:
    raw = str(os.environ.get(TASK_STATE_ENV, "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def bindTurnComputerState() -> Optional[Any]:
    """轮首在父任务上下文里预绑定本轮状态对象（与耗时累加器同纪律）。

    工具执行经 `ToolCoordinator` 在子任务里跑，子任务若首次创建对象只会写进
    自己的 context 副本；必须在父上下文先绑定，子任务与后续 `computer_status`
    才共享同一对象引用。
    """
    if not taskStateEnabled():
        return None
    try:
        from neurova.computer_use.scoped_state import currentSessionScope
        from neurova.core import turn_context as tc

        scope = currentSessionScope()
        if scope is None:
            return None
        return tc.currentTurnComputerState(scope)
    except Exception:  # noqa: BLE001 - 绑定失败按未启用状态（不阻断对话）
        return None


def noteComputerTool(toolName: str) -> None:
    """电脑工具调用后更新轮级只看不做连击（只读观察 +1，动作/变更清零）。"""
    if not taskStateEnabled():
        return
    name = str(toolName or "")
    if not name or name == "computer_fast":
        return
    try:
        from neurova.computer_use import fast_batch, runtime_policy
        from neurova.computer_use.scoped_state import currentSessionScope
        from neurova.core import turn_context as tc

        if fast_batch.inFastBatch():
            return  # 快批整体在 attachTaskState 记账，逐步事件不重复计数
        scope = currentSessionScope()
        if scope is None:
            return
        state = tc.currentTurnComputerState(scope)
        if name in runtime_policy.desktopReadOnlyTools() and name not in _META_READ_ONLY:
            state.recordLookOnly()
        else:
            state.recordAction()
    except Exception:  # noqa: BLE001 - 状态记账永不影响工具主流程
        pass


def _stallSnapshot() -> Dict[str, Any]:
    try:
        from neurova.computer_use import get_computer_use_manager

        guard = get_computer_use_manager().stallGuard()
        snapshot = getattr(guard, "snapshot", None)
        if callable(snapshot):
            return dict(snapshot())
        return {
            "enabled": bool(getattr(guard, "enabled", False)),
            "streak": int(getattr(guard, "streak", 0) or 0),
            "signal": bool(getattr(guard, "lastSignal", None)),
            "last": getattr(guard, "lastSignal", None),
        }
    except Exception:  # noqa: BLE001 - 管理器不可用时如实报无信号
        return {"enabled": False, "streak": 0, "signal": False, "last": None}


def _previousFailureCount(executor: Any, tenantId: str, sessionKey: str) -> int:
    """读既有 retry 门抑制登记；无则读最近 tool_call_journal 失败终态条数。"""
    try:
        retryLedger = getattr(executor, "_retryLedger", None)
        if isinstance(retryLedger, dict):
            lock = getattr(executor, "_retryLedgerLock", None)
            if lock is not None:
                with lock:
                    entries = list(retryLedger.values())
            else:
                entries = list(retryLedger.values())
            suppressed = sum(
                1 for item in entries
                if isinstance(item, dict) and item.get("state") == "suppressed"
            )
            if suppressed:
                return suppressed
    except Exception:  # noqa: BLE001
        pass
    try:
        from neurova.core.identity_context import get_request_user_id
        from neurova.core.tool_call_journal import get_tool_call_journal

        user = get_request_user_id() or "anonymous"
        journal = get_tool_call_journal()
        rows = journal.recentEntries(
            tool_name="computer_fast",
            limit=5,
            scopePrefix=f"{user}:{sessionKey}",
            tenantId=tenantId,
        )
        streak = 0
        for row in rows:
            if str(row.get("status") or "") in ("failed", "unknown"):
                streak += 1
            else:
                break
        return streak
    except Exception:  # noqa: BLE001 - 账本不可读按 0（不阻断）
        return 0


def _repeatedFailureCount(
    executor: Any, tenantId: str, sessionKey: str, *, success: bool
) -> int:
    if success:
        return 0
    return _previousFailureCount(executor, tenantId, sessionKey) + 1


def _unverifiedCount(tenantId: str, sessionKey: str) -> int:
    try:
        from neurova.computer_use import verification_ledger

        return int(verification_ledger.count(tenantId, sessionKey))
    except Exception:  # noqa: BLE001
        return 0


def _stateDict(
    state: Any, tenantId: str, ledgerSessionKey: str, repeated: int
) -> Dict[str, Any]:
    return {
        "remaining_fast_calls": max(
            0, fast_batch.MAX_FAST_CALLS_PER_TURN - int(state.fastCalls)
        ),
        "remaining_steps": max(
            0, fast_batch.MAX_FAST_STEPS_PER_TURN - int(state.fastSteps)
        ),
        "unverified_actions": _unverifiedCount(tenantId, ledgerSessionKey),
        "stall": _stallSnapshot(),
        "last_effect": str(state.lastEffect or ""),
        "repeated_failure": int(repeated),
    }


def _appendHint(result: Dict[str, Any], extra: str) -> bool:
    text = str(extra or "").strip()
    if not text:
        return False
    current = str(result.get("next_hint") or "")
    if text in current:
        return False
    result["next_hint"] = (current + ("；" if current else "") + text).strip()
    return True


async def attachTaskState(
    *,
    executor: Any,
    result: Dict[str, Any],
    plan: Any = None,
    tenantId: str = "",
    sessionKey: str = "",
    ledgerSessionKey: str = "",
) -> Dict[str, Any]:
    """更新轮级状态并把紧凑 `state` 附到结果顶层；阈值/快判定器仅补充 next_hint。"""
    if not isinstance(result, dict) or not taskStateEnabled():
        return result
    scope = None
    try:
        from neurova.computer_use.scoped_state import SessionScope

        scope = SessionScope(tenantId, sessionKey)
    except Exception:  # noqa: BLE001 - 缺合法 scope 不落默认桶、不附 state
        scope = None
    if scope is None:
        return result
    from neurova.core import turn_context as tc

    state = tc.currentTurnComputerState(scope)
    steps = ()
    if plan is not None and hasattr(plan, "steps"):
        try:
            steps = tuple(plan.steps())
        except Exception:  # noqa: BLE001
            steps = ()
    lookOnly = bool(steps) and all(getattr(step, "action", "") == "wait" for step in steps)
    executed = int(result.get("executed_steps") or 0)
    effect = str(result.get("batch_effect") or "")
    state.recordFastCall(steps=executed, effect=effect, lookOnly=lookOnly)

    effectiveLedgerSession = str(ledgerSessionKey or sessionKey or "")
    repeated = _repeatedFailureCount(
        executor, tenantId, effectiveLedgerSession, success=bool(result.get("success"))
    )

    # 阈值确定性文案（单源阈值/文案在 fast_batch）
    notice = state.consumePendingNotice()
    if notice:
        _appendHint(result, notice)
    if repeated >= fast_batch.REPEATED_FAILURE_NOTICE_THRESHOLD:
        if _appendHint(result, fast_batch.REPEATED_FAILURE_NOTICE):
            state.noticesEmitted += 1

    # 达阈值才请快判定器补充有界建议（失败/超时自动规则回落；不改 action_result）
    if notice or repeated >= fast_batch.REPEATED_FAILURE_NOTICE_THRESHOLD:
        try:
            from neurova.computer_use import fast_decider

            advice = await fast_decider.adviseFastDecision(
                "needs_replan",
                {
                    "success": bool(result.get("success")),
                    "batch_effect": effect,
                    "completion": result.get("completion"),
                    "stop_reason": result.get("stop_reason") or "",
                    "last_effect": state.lastEffect,
                    "repeated_failure": repeated,
                    "consecutive_look_only": state.consecutiveLookOnly,
                    "stall": _stallSnapshot(),
                    "executed_steps": executed,
                    "total_steps": result.get("total_steps"),
                },
                state=state,
            )
            if isinstance(advice, dict):
                _appendHint(result, str(advice.get("hint") or ""))
        except Exception:  # noqa: BLE001 - 判定器故障不阻断主流程
            pass

    result["state"] = _stateDict(state, tenantId, effectiveLedgerSession, repeated)
    return result


def stateSummary(tenantId: str, sessionKey: str) -> Dict[str, Any]:
    """computer_status 只读展示：同一 TurnComputerState 计数（不新建状态）。"""
    if not taskStateEnabled():
        return {"enabled": False, "active": False}
    out: Dict[str, Any] = {
        "enabled": True,
        "active": False,
        "fast_calls": 0,
        "fast_steps": 0,
        "remaining_fast_calls": fast_batch.MAX_FAST_CALLS_PER_TURN,
        "remaining_steps": fast_batch.MAX_FAST_STEPS_PER_TURN,
        "last_effect": "",
        "consecutive_look_only": 0,
        "notices_emitted": 0,
        "decider_calls": 0,
    }
    try:
        from neurova.core import turn_context as tc

        state = tc.getTurnComputerState()
        if (
            state is not None
            and state.scope.tenantId == str(tenantId or "")
            and state.scope.sessionKey == str(sessionKey or "")
        ):
            out.update(
                active=True,
                fast_calls=state.fastCalls,
                fast_steps=state.fastSteps,
                remaining_fast_calls=max(
                    0, fast_batch.MAX_FAST_CALLS_PER_TURN - state.fastCalls
                ),
                remaining_steps=max(
                    0, fast_batch.MAX_FAST_STEPS_PER_TURN - state.fastSteps
                ),
                last_effect=state.lastEffect,
                consecutive_look_only=state.consecutiveLookOnly,
                notices_emitted=state.noticesEmitted,
                decider_calls=state.deciderCalls,
            )
    except Exception:  # noqa: BLE001 - 状态读面失败按空态
        pass
    return out
