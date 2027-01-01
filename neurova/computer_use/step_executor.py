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
  `completion/batch_effect` 取各步最弱档；
- A5：像素动作逐步前后抓帧（`frame_cache.captureFrame`，受 `NEUROVA_CU_FAST_FRAMES`
  与 `NEUROVA_CU_EFFECT_CHECK` 双门控）并过 `effect_check.checkStepEffect`，自动尝试
  UIA 控件值/窗口标题/OCR 语义佐证；每步写一条最终档到 `verification_ledger`
  （稳定 action_id=`<plan.digest[:12]>-<step.index>`），批内步骤事件不再重复记账。
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.computer_use import action_result as ar
from neurova.computer_use import effect_check
from neurova.computer_use import fast_batch as _fast_batch
from neurova.computer_use import frame_cache
from neurova.computer_use.fast_batch import FAST_ACTIONS, FastPlan, FastStep
from neurova.core.logger import get_logger

logger = get_logger(__name__)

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
    tenant_id: str = ""
    session_key: str = ""
    policy_version: str = ""


def _routeForTool(toolName: str) -> Tuple[str, str]:
    """回退收据路线（单源在 `effect_check.routeForTool`）。"""
    return effect_check.routeForTool(toolName)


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
    from neurova.computer_use import desktop_policy

    gate = desktop_policy.preDispatchGate(
        step.tool,
        step.params,
        tenantId=receipt.tenant_id,
        sessionKey=receipt.session_key,
        expectedVersion=receipt.policy_version or None,
    )
    if gate is not None:
        route, _delivery = _routeForTool(step.tool)
        out: Dict[str, Any] = {
            "success": False,
            "error": gate["message"],
            "code": gate["code"],
            "action_result": ar.refused(route, gate["code"]),
        }
        for key in ("policy", "hit_test", "protected_entry"):
            if key in gate:
                out[key] = gate[key]
        return out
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
    except Exception as exc:  # noqa: BLE001 - 安全护栏不可判定时 fail-closed
        logger.warning("取消令牌读取失败，按拒绝执行处理: %s", exc, exc_info=True)
        return "cancel_guard_error"
    try:
        from neurova.computer_use import desktop_pause

        if desktop_pause.checkPaused(tenantId, sessionKey):
            try:
                cause = desktop_pause.pausedCause(tenantId, sessionKey)
            except Exception:  # noqa: BLE001 - 原因读取失败按普通暂停
                cause = None
            return "physical_takeover" if cause == "physical_takeover" else "paused"
    except Exception as exc:  # noqa: BLE001 - 安全护栏不可判定时 fail-closed
        logger.warning("暂停位读取失败，按拒绝执行处理: %s", exc, exc_info=True)
        return "pause_guard_error"
    try:
        from neurova.computer_use import delivery_policy

        decision = delivery_policy.checkForegroundForTarget(
            tenantId, sessionKey, targetWindowTitle=targetWindowTitle
        )
        if not decision.get("allowed") and str(decision.get("code") or "") == "user_control":
            return "user_control"
    except Exception as exc:  # noqa: BLE001 - 安全护栏不可判定时 fail-closed
        logger.warning("在场/接管探测失败，按拒绝执行处理: %s", exc, exc_info=True)
        return "user_control_guard_error"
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
    if stopReason in ("cancel_guard_error", "pause_guard_error", "user_control_guard_error"):
        return "安全护栏不可用，已拒绝执行剩余步骤；待护栏恢复后重新授权再继续，不要重放已执行步骤"
    if stopReason in ("cancelled", "paused", "user_control", "authorization_missing"):
        return "已停止剩余步骤；待恢复/重新授权后再继续，不要重放已执行步骤"
    if stopReason == "physical_takeover":
        return "本地用户已接管输入（物理接管）：Agent 已暂停并释放按住输入；需用户在本地恢复后才可继续"
    if stopReason == "suspected_noop":
        return effect_check.NO_CHANGE_HINT + "；已停止剩余步骤"
    if stopReason:
        return (
            "已停止剩余步骤；先重新观察（computer_screenshot / computer_dom_snapshot）"
            "再决定下一步，不要重放已执行步骤"
        )
    if needsObservation:
        return "结果未核实已记入 unverified_actions；完成前用 computer_verify 复合并清账"
    return ""


async def _captureStepFrame(scope: Any, manager: Any, source: str) -> Any:
    """按需抓一帧步骤像素帧（cache=False 内存图快路径；无 scope/失败如实 None）。"""
    if scope is None:
        return None
    from neurova.computer_use import frame_cache

    try:
        return await asyncio.to_thread(
            frame_cache.captureFrame,
            scope,
            manager,
            source=source,
            issue=False,
            cache=False,
        )
    except Exception:  # noqa: BLE001 - 抓帧失败按无帧（effect_check 保持 unverifiable）
        return None


async def _settleStepAfterFrames(
    scope: Any,
    manager: Any,
    beforeFrame: Any,
    *,
    diffOut: Optional[Dict[str, Any]] = None,
) -> Optional[Any]:
    """AS-E3/E5/E9：动作后自适应抓后帧（内存 PIL 图或字节载荷贯穿后续核验）。

    经 frame_cache.waitForStepSettle：有动作前帧先等最小渲染窗口再抓帧差分，
    已变化立即返回；未变化/不可判定轮询到 settle 上限返回末帧；无动作前帧
    保持固定等待语义。`diffOut` 透传收集对 before 的差分结果供 effect_check 复用。
    任何异常/抓帧失败如实返回 None（不阻断核验）。
    """
    if scope is None:
        return None
    from neurova.computer_use import frame_cache

    beforePayload = frame_cache.framePayload(beforeFrame) if beforeFrame is not None else None

    def captureAfter() -> Optional[Any]:
        frame = frame_cache.captureFrame(
            scope, manager, source="fast_step_after", issue=False, cache=False
        )
        return frame_cache.framePayload(frame) if frame is not None else None

    try:
        return await asyncio.to_thread(
            frame_cache.waitForStepSettle,
            beforePayload,
            captureAfter,
            diffOut=diffOut,
        )
    except Exception as exc:  # noqa: BLE001 - settle 失败不阻断核验
        logger.debug("步骤后自适应 settle 失败，继续核验: %s", exc, exc_info=True)
        return None


async def _settledRefreshPayload(
    scope: Any, manager: Any, reusePayload: Any, *, source: str = "fast_batch"
) -> Optional[Any]:
    """AS-E9：批末把末步后帧稳定性等待到一张 settled 图（供面板补拍复用）。"""
    if scope is None or manager is None or reusePayload is None:
        return None
    from neurova.computer_use import frame_cache

    def captureFresh() -> Optional[Any]:
        candidate = frame_cache.captureFrame(
            scope, manager, source=source, issue=False, cache=False
        )
        return frame_cache.framePayload(candidate) if candidate is not None else None

    try:
        return await asyncio.to_thread(
            frame_cache.waitForFrameStable, reusePayload, captureFresh
        )
    except Exception as exc:  # noqa: BLE001 - 稳定性等待失败按无 settled 帧
        logger.debug("批末 settled 面板帧失败: %s", exc, exc_info=True)
        return None


def _ledgerSessionKey(executor: Any, fallback: str) -> str:
    """账本会话键与既有 `_emit_computer_event`/`computer_status`/`computer_verify` 对齐。

    真实执行器直接读 `agent.current_session_id`（无会话即空，镜像既有接缝早退）；
    无 `_agent` 的测试/替身执行器沿用调用方 sessionKey。
    """
    if hasattr(executor, "_agent"):
        try:
            return str(getattr(executor._agent, "current_session_id", "") or "")
        except Exception:  # noqa: BLE001
            return ""
    return str(fallback or "")


def _recordStepLedger(
    tenantId: str,
    sessionKey: str,
    plan: FastPlan,
    step: FastStep,
    actionResult: Dict[str, Any],
) -> None:
    """每步最终档写入既有未核实账本（只记 unverifiable/suspected_noop/outcome_unknown）。"""
    if not sessionKey:
        return
    try:
        from neurova.computer_use import verification_ledger

        target = ""
        try:
            from neurova.tool_layers.computer_tools import describe_computer_action

            target = describe_computer_action(step.tool, step.params)
        except Exception:  # noqa: BLE001 - 摘要失败不影响账本条目
            target = ""
        verification_ledger.record(
            tenantId,
            sessionKey,
            tool=step.tool,
            actionResult=actionResult,
            actionId=f"{plan.digest[:12]}-{step.index}",
            target=target,
        )
    except Exception as exc:  # noqa: BLE001 - 账本写入失败不改变执行结果
        logger.warning("步骤审计账本写入失败（tool=%s）: %s", step.tool, exc, exc_info=True)


def _fastFramesEnabled() -> bool:
    raw = str(os.environ.get("NEUROVA_CU_FAST_FRAMES", "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _buildSemanticProbe(
    beforeFrame: Any,
    afterFrame: Any,
    beforeEditable: Optional[str],
    beforeTitle: Optional[str],
    user_activity: Any,
) -> Callable[[FastStep, Dict[str, Any]], List[str]]:
    """自动语义佐证闭包：UIA 控件读回 / 前台窗口标题变化 / OCR 文本回读（均 fail-soft）。"""

    def probe(step: FastStep, _base: Dict[str, Any]) -> List[str]:
        evidence: List[str] = []
        if step.action in ("type", "paste"):
            evidence.extend(effect_check.probeEditableReadback(step, beforeEditable))
        if not evidence and beforeTitle is not None:
            try:
                afterTitle = user_activity.foregroundWindowTitle()
            except Exception:  # noqa: BLE001 - 标题读不到按无变化证据
                afterTitle = None
            if afterTitle is not None and afterTitle != beforeTitle:
                evidence.append("window_change")
        if not evidence and step.action in ("type", "paste"):
            evidence.extend(effect_check.probeOcrReadback(step, afterFrame, beforeFrame))
        return evidence

    return probe


async def _offerFreshFrame(
    decision: Any,
    tenantId: str,
    sessionKey: str,
    *,
    reuseBytes: Optional[Any] = None,
    refreshOut: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """批末申请一次新鲜帧（仅 vision 模型 / fast 模式；预算已占或被禁则如实回报）。

    AS-E3/E5：传入 `reuseBytes`（末步自适应抓到的后帧载荷：bytes 或内存 PIL 图）
    时，以它为基线做稳定性等待（`waitForFrameStable`），未变化立即签发——内存图
    仅在签发时编一次 PNG（`issueFrameFromImage`）；无基线保持存量固定等待+抓帧路径。
    AS-E9：传入 `refreshOut` 时把 settled 帧写入 `refreshOut["payload"]`（vision/非
    vision 均可用），供 `computer_fast` 面板补拍直接复用，免再抓一次 JPEG + 等待。
    """
    if not _fastFramesEnabled():
        return {"fresh_frame_offered": False, "fresh_frame_omitted": "frames_disabled",
                "fresh_frame_id": ""}
    profile = getattr(decision, "profile", None) or {}
    if not bool(profile.get("vision")):
        if refreshOut is not None and reuseBytes is not None:
            try:
                from neurova.computer_use import get_computer_use_manager
                from neurova.computer_use.scoped_state import SessionScope

                scope = SessionScope(tenantId, sessionKey)
                manager = get_computer_use_manager()
                settled = await _settledRefreshPayload(scope, manager, reuseBytes)
                if settled is not None:
                    refreshOut["payload"] = settled
            except Exception as exc:  # noqa: BLE001 - 面板复用增强失败不影响 vision 判定
                logger.debug("非 vision 批末 settled 面板帧失败: %s", exc, exc_info=True)
        return {"fresh_frame_offered": False,
                "fresh_frame_omitted": "vision_unavailable", "fresh_frame_id": ""}
    from neurova.computer_use.scoped_state import SessionScope

    try:
        scope = SessionScope(tenantId, sessionKey)
    except Exception:  # noqa: BLE001 - 缺少合法作用域不落默认桶
        return {"fresh_frame_offered": False, "fresh_frame_omitted": "scope_unavailable",
                "fresh_frame_id": ""}
    from neurova.computer_use import frame_cache

    frame = None
    manager = None
    if reuseBytes is not None:
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
            settled = await _settledRefreshPayload(scope, manager, reuseBytes)
            if settled is not None:
                if refreshOut is not None:
                    refreshOut["payload"] = settled
                if isinstance(settled, (bytes, bytearray, memoryview)):
                    frame = await asyncio.to_thread(
                        frame_cache.issueFrameFromBytes,
                        scope, manager, bytes(settled), source="fast_batch",
                    )
                else:
                    frame = await asyncio.to_thread(
                        frame_cache.issueFrameFromImage,
                        scope, manager, settled, source="fast_batch",
                    )
        except Exception:  # noqa: BLE001 - 复用路径失败回退存量抓帧
            frame = None
    if frame is None:
        await asyncio.sleep(frame_cache.settleSeconds())
        try:
            if manager is None:
                from neurova.computer_use import get_computer_use_manager

                manager = get_computer_use_manager()
            frame = await asyncio.to_thread(
                frame_cache.captureFrame, scope, manager,
                source="fast_batch", issue=True,
            )
            if frame is not None and refreshOut is not None:
                refreshOut["payload"] = frame_cache.framePayload(frame)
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
    refreshOut: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """执行已授权的快批计划（单锚点+键盘尾链；逐步停止；绝不自动重试）。

    AS-E9：`refreshOut` 非 None 时回填 `{"payload": settled帧}`，供 `computer_fast`
    批末面板补拍直接复用（不再重抓 JPEG/重等）。
    """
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
        plan_digest=plan.digest,
        authorization_id=auth.auth_id,
        consumed=True,
        tenant_id=tenantId,
        session_key=sessionKey,
        policy_version=str(getattr(auth, "policy_version", "") or ""),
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
    lastStepAfterPayload: Optional[Any] = None
    ledgerSessionKey = _ledgerSessionKey(executor, sessionKey)

    checkEnabled = effect_check.effectCheckEnabled()
    framesEnabled = _fastFramesEnabled()
    frameScope = None
    frameManager = None
    if checkEnabled and framesEnabled:
        from neurova.computer_use.scoped_state import SessionScope

        try:
            frameScope = SessionScope(tenantId, sessionKey)
        except Exception:  # noqa: BLE001 - 缺合法作用域不落默认桶、不抓帧
            frameScope = None
        if frameScope is not None:
            try:
                from neurova.computer_use import get_computer_use_manager

                frameManager = get_computer_use_manager()
            except Exception:  # noqa: BLE001 - 管理器不可用由 captureFrame 如实返回 None
                frameManager = None

    with _fast_batch.fastBatchScope():
        for step in plan.steps():
            preStop = _preStepStop(tenantId, sessionKey, targetWindowTitle)
            if preStop:
                stopped = True
                stopReason = preStop
                stoppedAt = (step.index - 1) if step.index > 0 else None
                break
            isPixel = step.action in effect_check.PIXEL_ACTIONS
            useFrames = bool(checkEnabled and isPixel and frameScope is not None)
            beforeFrame: Any = None
            beforePayload: Optional[Any] = None
            beforeEditable: Optional[str] = None
            beforeTitle: Optional[str] = None
            if checkEnabled and isPixel:
                try:
                    beforeTitle = user_activity.foregroundWindowTitle()
                except Exception:  # noqa: BLE001 - 标题读不到按无参证
                    beforeTitle = None
                if step.action in ("type", "paste"):
                    beforeEditable = effect_check.readFocusedEditableValue()
                if useFrames:
                    beforeFrame = await _captureStepFrame(
                        frameScope, frameManager, "fast_step_before"
                    )
                    if beforeFrame is not None:
                        beforePayload = frame_cache.framePayload(beforeFrame)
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
            afterPayload: Optional[Any] = None
            lastStepAfterPayload = None
            stepDiffOut: Dict[str, Any] = {}
            if useFrames:
                afterPayload = await _settleStepAfterFrames(
                    frameScope, frameManager, beforeFrame, diffOut=stepDiffOut
                )
                if afterPayload is not None:
                    lastStepAfterPayload = afterPayload
            actionResult = _extractActionResult(step, result)
            if checkEnabled and isPixel:
                targetRegion = effect_check.targetRegionForStep(step)
                precomputedDiff = (
                    stepDiffOut.get("diff") if targetRegion is None else None
                )
                actionResult = effect_check.checkStepEffect(
                    step,
                    beforePayload,
                    afterPayload,
                    actionResult,
                    targetRegion,
                    semanticProbe=_buildSemanticProbe(
                        beforePayload, afterPayload, beforeEditable, beforeTitle, user_activity
                    ),
                    precomputedDiff=precomputedDiff,
                )
            _recordStepLedger(tenantId, ledgerSessionKey, plan, step, actionResult)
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
    # AS-E3：末步后帧存在时作为基线走稳定性等待/签发复用（免固定 300ms+重抓）
    # AS-E9：同时把 settled 帧回填 refreshOut 供面板补拍复用（vision/非 vision）
    envelope.update(
        await _offerFreshFrame(
            decision,
            tenantId,
            sessionKey,
            reuseBytes=lastStepAfterPayload,
            refreshOut=refreshOut,
        )
    )
    envelope["next_hint"] = _nextHint(stopReason, needsObservation)
    # B2：轮级轻量护栏状态（阈值/快判定器只补 next_hint，不覆盖 action_result）
    try:
        from neurova.computer_use import task_state

        envelope = await task_state.attachTaskState(
            executor=executor,
            result=envelope,
            plan=plan,
            tenantId=tenantId,
            sessionKey=sessionKey,
            ledgerSessionKey=ledgerSessionKey,
        )
    except Exception as exc:  # noqa: BLE001 - 状态护栏失败不阻断执行结果
        logger.warning("任务状态护栏更新失败: %s", exc, exc_info=True)

    # 自动断路器：按 (tenant, model) 滚动统计 fast 失败/未核实率（A1 单源）
    modelName = ""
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
    except Exception as exc:  # noqa: BLE001 - 断路器记账失败不影响结果
        logger.warning(
            "fast 自动断路器记账失败（tenant=%s, model=%s）: %s",
            tenantId, modelName, exc, exc_info=True,
        )
    return envelope
