# -*- coding: utf-8 -*-
"""快模共享步骤执行器（A3）——薄适配层：不复制任何动作实现。

契约：
- `runStep(executor, step, receipt)` 是快模触达既有 `_execute_computer_*`
  执行体的唯一入口（方法名按 `_builtin_dispatch` 同源解析，目标工具必须与
  `FAST_ACTIONS` 映射一致）；`receipt` 缺失/未登记/摘要不符 → 抛 `StepRefusal`
  且零调用；
- `runFastPlan(executor, plan, ...)` 只消费 `DesktopAuthorizer` 签发的授权槽凭证
  （`consumeAuthorization` 单次消费，digest/租户/会话必须匹配；无凭证 = 0 动作）；
- 批内逐步检查取消令牌 / 暂停位 / 目标窗口感知在场让位；任何拒绝/失败/未知/
  suspected_noop/异常立即停步且**绝不自动重试**；不经 `ToolExecutor.execute`
  重入（避免嵌套 journal/审批）；
- 返回信封不含 base64；`success` 只表示本次调用执行完成（不代表任务完成），
  `completion/batch_effect` 取各步最弱档（A5 起接 `effect_check` 语义佐证）。
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from neurova.computer_use import action_result as ar
from neurova.computer_use import fast_batch as _fast_batch
from neurova.computer_use.fast_batch import FAST_ACTIONS, FastPlan, FastStep

__all__ = [
    "StepRefusal",
    "StepReceipt",
    "runStep",
    "runFastPlan",
]

_EFFECT_RANK: Dict[str, int] = {
    "refused": 0,
    "outcome_unknown": 1,
    "suspected_noop": 2,
    "unverifiable": 3,
    "partial": 4,
    "confirmed": 5,
}


class StepRefusal(RuntimeError):
    """步骤适配层内部拒绝（缺凭证/目标不符/执行体未注册）——零调用。"""

    def __init__(self, code: str = "permission_required", message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


@dataclass
class StepReceipt:
    """步骤执行凭证（由 runFastPlan 在消费授权后签发）。"""

    plan_digest: str
    authorization_id: str
    consumed: bool = False


def _routeForTool(toolName: str) -> Tuple[str, str]:
    """回退收据路线（仅当既有执行体未附 action_result 时用于封闭契约）。"""
    if toolName in ("computer_click_element", "computer_set_value"):
        return "uia", "background"
    if toolName == "computer_wait":
        return "uia", "background"
    if toolName in ("computer_click", "computer_type", "computer_key",
                    "computer_paste", "computer_drag", "computer_scroll",
                    "computer_click_mark", "computer_click_text"):
        return "global_input", "foreground"
    return "global_input", "foreground"


def _isStepSuccess(result: Any) -> bool:
    """成败判据单源：委托执行咽喉同一 `toolResultIsSuccess`（不写第二份内容判据）。"""
    from neurova.tool_layers.tool_result_contract import toolResultIsSuccess

    return bool(toolResultIsSuccess(result))


def _extractActionResult(step: FastStep, result: Any) -> Dict[str, Any]:
    """每步 action_result 必须落在封闭契约内（缺失时按既有路线补诚实档）。"""
    if isinstance(result, dict) and isinstance(result.get("action_result"), dict):
        return result["action_result"]
    route, delivery = _routeForTool(step.tool)
    if _isStepSuccess(result):
        return ar.build(route, "unverifiable", delivery=delivery, retry="reobserve")
    code = str((result or {}).get("code") or "") if isinstance(result, dict) else ""
    if code not in ar.REFUSAL_CODES:
        code = "backend_error"
    return ar.refused(route, code)


async def runStep(
    executor: Any, step: FastStep, receipt: Optional[StepReceipt]
) -> Dict[str, Any]:
    """唯一执行体适配入口：校验凭证后调用既有 `_execute_computer_*` 方法。"""
    from neurova.computer_use import desktop_authorizer

    if receipt is None or not getattr(receipt, "plan_digest", ""):
        raise StepRefusal("permission_required", "缺少批量授权凭证（receipt），零调用")
    if not isinstance(step, FastStep):
        raise StepRefusal("missing_params", "步骤对象非法")
    spec = FAST_ACTIONS.get(step.action)
    if spec is None or spec["tool"] != step.tool:
        raise StepRefusal(
            "unsupported_method", f"步骤动作与目标工具不一致: {step.action} -> {step.tool}"
        )
    if not desktop_authorizer.isIssuedAuthorization(receipt.authorization_id):
        raise StepRefusal("permission_required", "授权凭证未登记或已失效")
    if desktop_authorizer.authorizationDigest(receipt.authorization_id) != receipt.plan_digest:
        raise StepRefusal("permission_required", "授权凭证与计划摘要不一致")
    methodName = executor._builtin_dispatch.get(step.tool)
    if not methodName:
        raise StepRefusal("unsupported_method", f"执行体未注册: {step.tool}")
    fn = getattr(executor, methodName, None)
    if not callable(fn):
        raise StepRefusal("unsupported_method", f"执行体方法缺失: {methodName}")
    return await fn(dict(step.params))


def _currentTenantOrEmpty() -> str:
    try:
        from neurova.auth.user_group_model import currentUserTenantId

        return str(currentUserTenantId() or "")
    except Exception:  # noqa: BLE001
        return ""


def _preStepStop(tenantId: str, sessionKey: str, targetWindowTitle: Optional[str]) -> str:
    """逐步停止条件：取消令牌 > 暂停位 > 目标窗口感知在场让位。"""
    try:
        from neurova.core import cancel_token as _ct

        token = _ct.getTurnCancelToken()
        if token is not None and token.cancelled():
            return "cancelled"
    except Exception:  # noqa: BLE001 - 取消令牌不可读不臆造停止
        pass
    try:
        from neurova.computer_use import desktop_pause

        if desktop_pause.checkPaused(tenantId, sessionKey):
            return "paused"
    except Exception:  # noqa: BLE001
        pass
    try:
        from neurova.computer_use import delivery_policy

        decision = delivery_policy.checkForegroundForTarget(
            tenantId, sessionKey, targetWindowTitle=targetWindowTitle
        )
        if not decision.get("allowed") and str(decision.get("code") or "") == "user_control":
            return "user_control"
    except Exception:  # noqa: BLE001 - 在场探测故障不阻断（Stop/cancel 仍生效）
        pass
    return ""


def _stepStopReason(result: Any, actionResult: Dict[str, Any]) -> str:
    if not _isStepSuccess(result):
        refusalCode = str(actionResult.get("refusal_code") or "")
        if actionResult.get("effect") == "refused" and refusalCode:
            return refusalCode
        return "step_failed"
    effect = str(actionResult.get("effect") or "")
    if effect in ("refused", "suspected_noop", "outcome_unknown"):
        return effect
    return ""


def _authorizationRefusal(decision: Any) -> Dict[str, Any]:
    return {
        "success": False,
        "mode": "fast",
        "mode_reason": str(getattr(decision, "reason", "") or ""),
        "error": "缺少或失效的批量授权凭证（零动作）",
        "code": "permission_required",
        "action_result": ar.refused("global_input", "permission_required"),
        "anchor": None,
        "followups": [],
        "stopped_at": None,
        "stop_reason": "authorization_missing",
        "batch_effect": "refused",
        "completion": "refused",
        "needs_observation": True,
        "fresh_frame_offered": False,
        "next_hint": "缺少有效授权：禁止重放；重新发起调用由共享授权器重新授权",
    }


def _nextHint(stopReason: str, needsObservation: bool) -> str:
    if stopReason in ("cancelled", "paused", "user_control", "authorization_missing"):
        return "已停止剩余步骤；待恢复/重新授权后再继续，不要重放已执行步骤"
    if stopReason:
        return (
            "已停止剩余步骤；先重新观察（computer_screenshot / computer_dom_snapshot）"
            "再决定下一步，不要重放已执行步骤"
        )
    if needsObservation:
        return "结果未核实已记入 unverified_actions；完成前用 computer_verify 复合并清账"
    return ""


def _fastFramesEnabled() -> bool:
    raw = str(os.environ.get("NEUROVA_CU_FAST_FRAMES", "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


async def _offerFreshFrame(
    decision: Any, tenantId: str, sessionKey: str
) -> Dict[str, Any]:
    """批末申请一次新鲜帧（仅 vision 模型 / fast 模式；预算已占或被禁则如实回报）。"""
    if not _fastFramesEnabled():
        return {"fresh_frame_offered": False, "fresh_frame_omitted": "frames_disabled",
                "fresh_frame_id": ""}
    profile = getattr(decision, "profile", None) or {}
    if not bool(profile.get("vision")):
        return {"fresh_frame_offered": False,
                "fresh_frame_omitted": "vision_unavailable", "fresh_frame_id": ""}
    from neurova.computer_use.scoped_state import SessionScope

    try:
        scope = SessionScope(tenantId, sessionKey)
    except Exception:  # noqa: BLE001 - 缺少合法作用域不落默认桶
        return {"fresh_frame_offered": False, "fresh_frame_omitted": "scope_unavailable",
                "fresh_frame_id": ""}
    from neurova.computer_use import frame_cache

    await asyncio.sleep(frame_cache.settleSeconds())
    try:
        from neurova.computer_use import get_computer_use_manager

        manager = get_computer_use_manager()
        frame = await asyncio.to_thread(
            frame_cache.captureFrame, scope, manager,
            source="fast_batch", issue=True,
        )
    except Exception:  # noqa: BLE001 - 抓帧失败如实回报，不伪造
        frame = None
    if frame is None:
        return {"fresh_frame_offered": False, "fresh_frame_omitted": "capture_failed",
                "fresh_frame_id": ""}
    from neurova.core import turn_context as _tc

    accepted = False
    try:
        accepted = bool(_tc.requestTurnVision(
            frame_cache.encodePngBase64(frame.pngBytes),
            "fast_batch",
            toolName="computer_fast",
            mime="image/png",
            frameId=frame.frame_id,
        ))
    except Exception:  # noqa: BLE001 - 预算写入失败按未给出
        accepted = False
    if accepted:
        return {"fresh_frame_offered": True, "fresh_frame_omitted": "",
                "fresh_frame_id": frame.frame_id}
    try:
        budgetUsed = (
            _tc.peekTurnPerceptionImage() is not None
            or _tc.turnPerceptionGivenCount() >= _tc.turnVisionBudgetLimit()
        )
    except Exception:  # noqa: BLE001
        budgetUsed = False
    return {
        "fresh_frame_offered": False,
        "fresh_frame_omitted": "turn_budget_used" if budgetUsed else "budget_rejected",
        "fresh_frame_id": "",
    }


async def runFastPlan(
    executor: Any,
    plan: FastPlan,
    *,
    decision: Any,
    tenantId: str = "",
    sessionKey: str = "",
) -> Dict[str, Any]:
    """执行已授权的快批计划（单锚点+键盘尾链；逐步停止；绝不自动重试）。"""
    from neurova.computer_use import desktop_authorizer, mode_resolver, user_activity

    startedAt = time.perf_counter()
    auth = desktop_authorizer.consumeAuthorization(
        plan.digest, tenant_id=tenantId, session_key=sessionKey
    )
    if auth is None:
        return _authorizationRefusal(decision)
    if auth.requires_sandbox:
        try:
            from neurova.computer_use import get_active_remote_desktop

            activeRemote = get_active_remote_desktop() is not None
        except Exception:  # noqa: BLE001
            activeRemote = False
        if not activeRemote:
            out = _authorizationRefusal(decision)
            out["error"] = "授权要求隔离沙箱会话执行，但当前未绑定隔离平面（零动作）"
            out["code"] = "sandbox_session_required"
            out["action_result"] = ar.refused("global_input", "sandbox_session_required")
            return out

    receipt = StepReceipt(
        plan_digest=plan.digest, authorization_id=auth.auth_id, consumed=True
    )
    try:
        targetWindowTitle = user_activity.foregroundWindowTitle()
    except Exception:  # noqa: BLE001 - 目标窗口未知时不自动让位
        targetWindowTitle = None
    for step in plan.steps():
        candidate = (step.params or {}).get("window_title")
        if candidate:
            targetWindowTitle = str(candidate)
            break

    anchorRecord: Optional[Dict[str, Any]] = None
    followupRecords: List[Dict[str, Any]] = []
    stopped = False
    stopReason = ""
    stoppedAt: Optional[int] = None
    executed = 0
    effects: List[str] = []

    with _fast_batch.fastBatchScope():
        for step in plan.steps():
            preStop = _preStepStop(tenantId, sessionKey, targetWindowTitle)
            if preStop:
                stopped = True
                stopReason = preStop
                stoppedAt = (step.index - 1) if step.index > 0 else None
                break
            stepStarted = time.perf_counter()
            exceptionHit = False
            try:
                result = await runStep(executor, step, receipt)
            except Exception as exc:  # noqa: BLE001 - 步骤异常不重试、如实成拒
                exceptionHit = True
                result = {
                    "success": False,
                    "error": f"步骤执行异常: {type(exc).__name__}: {exc}",
                    "code": "backend_error",
                }
            elapsedMs = round((time.perf_counter() - stepStarted) * 1000.0, 2)
            executed += 1
            actionResult = _extractActionResult(step, result)
            effect = str(actionResult.get("effect") or "")
            effects.append(effect)
            record: Dict[str, Any] = {
                "action": step.action,
                "tool": step.tool,
                "success": _isStepSuccess(result),
                "action_result": actionResult,
                "elapsed_ms": elapsedMs,
            }
            if step.role == "anchor":
                anchorRecord = record
            else:
                followupRecords.append({"index": step.index, **record})

            stop = "step_exception" if exceptionHit else _stepStopReason(result, actionResult)
            if stop:
                stopped = True
                stopReason = stop
                stoppedAt = step.index
                break

    if not effects:
        batchEffect = "refused"
    else:
        batchEffect = min(effects, key=lambda e: _EFFECT_RANK.get(e, 0))
    completion = batchEffect
    allSuccess = bool(
        anchorRecord is not None
        and anchorRecord["success"]
        and all(item["success"] for item in followupRecords)
    )
    success = bool((not stopped) and allSuccess and executed == plan.total_steps())
    needsObservation = bool(stopped or batchEffect != "confirmed")
    envelope: Dict[str, Any] = {
        "success": success,
        "mode": "fast",
        "mode_reason": str(getattr(decision, "reason", "") or ""),
        "anchor": anchorRecord,
        "followups": followupRecords,
        "stopped_at": stoppedAt,
        "stop_reason": stopReason,
        "batch_effect": batchEffect,
        "completion": completion,
        "needs_observation": needsObservation,
        "executed_steps": executed,
        "total_steps": plan.total_steps(),
        "frame_id": plan.frame_id,
        "fresh_frame_offered": False,
        "fresh_frame_omitted": "",
        "fresh_frame_id": "",
        "next_hint": _nextHint(stopReason, needsObservation),
    }
    # A4：批末只申请一次新鲜帧（成功或停步；不按步申请、不覆盖已有待取图）
    envelope.update(await _offerFreshFrame(decision, tenantId, sessionKey))
    envelope["next_hint"] = _nextHint(stopReason, needsObservation)

    # 自动断路器：按 (tenant, model) 滚动统计 fast 失败/未核实率（A1 单源）
    try:
        modelName = str((getattr(decision, "profile", None) or {}).get("model") or "")
        if modelName:
            mode_resolver.recordFastOutcome(
                tenantId,
                modelName,
                success=success,
                unverified=batchEffect in ("unverifiable", "suspected_noop", "outcome_unknown"),
                latencyMs=(time.perf_counter() - startedAt) * 1000.0,
            )
    except Exception:  # noqa: BLE001 - 断路器记账失败不影响结果
        pass
    return envelope
