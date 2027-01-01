# -*- coding: utf-8 -*-
"""共享桌面动作授权器（A3）——慢模/快模同一授权入口（不新建第二审批系统）。

## 结构（R1/R6）

- `authorizeSingle(executor, tool_name, params)`：慢模逐工具门（`runtime_policy`
  最严决策 + `ApprovalManager` 单次问询），逐项行为等价于原 `_desktop_runtime_gate`；
- `authorizePlan(plan, ctx)`：快模整批授权——对批内每个映射工具取 `runtime_policy`
  **最严**决策，再叠加 `fast_risk` 五类显式信号，按 D9 智能路由：
  低风险直行；高风险/不可逆且有可用隔离平面 → 自动沙箱执行；
  仅不可逆且无可用隔离 → `ApprovalManager` 单次问询（metadata 只含 canonical
  `plan_digest` 与本地动作事实，**不含模型自述**）；审批/沙箱不可用 fail-closed。
- `PlanAuthorization`：绑定 canonical `plan_digest`、租户/会话段、单次消费；由
  模块注册表登记，伪造对象（未登记）在消费时被拒。执行期经 ContextVar 槽传递，
  `SharedStepExecutor` 无槽/ digest 不符/已消费 = 0 动作。
- 批准重放（skip_governance / gate_bypassed）旁路运行门但仍生成带当前 digest 的
  授权凭证（重算 digest 不一致即重新授权，绝不会无凭证执行）。

## 本模块不做什么

不发动作、不弹 UI、不改模型；审批创建立即返回"待批"结构化拒绝（由既有点单
端点/SSE 呈现与重放），不等待也不自动重试。
"""
from __future__ import annotations

import contextvars
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple

__all__ = [
    "PlanAuthorization",
    "AuthorizationContext",
    "authorizePlan",
    "authorizeSingle",
    "gateFastPlan",
    "fastPlanNeedsSandbox",
    "bindPlanAuthorization",
    "resetPlanAuthorization",
    "currentAuthorization",
    "consumeAuthorization",
    "isIssuedAuthorization",
    "authorizationDigest",
    "resetIssuedForTest",
]


@dataclass
class PlanAuthorization:
    """一次快批执行的不可伪造授权凭证（单次消费；绑定 canonical plan_digest）。"""

    auth_id: str
    plan_digest: str
    action: str = "proceed"           # proceed | require_sandbox
    risk: str = "low"                 # low | risky | bypassed
    signals: Tuple[str, ...] = ()
    requires_sandbox: bool = False
    approval_id: str = ""
    tenant_id: str = ""
    session_key: str = ""
    policy_version: str = ""
    consumed: bool = False


@dataclass
class AuthorizationContext:
    """授权输入（纯数据；外部依赖以闭包注入，便于纯函数测试）。"""

    runtime_mode: str = "full"
    gate_bypassed: bool = False
    active_remote: bool = False
    pool_available: bool = False
    risk_gate_enabled: Optional[bool] = None
    model_effect: Any = None
    approval_minter: Optional[Callable[[Any, Any, str], Tuple[str, Any]]] = None
    tenant_id: str = ""
    session_key: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)


_ISSUED_LOCK = threading.RLock()
_ISSUED: Dict[str, PlanAuthorization] = {}
_AUTH_SLOT: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "neurova_cu_plan_authorization", default=None
)


def _registerAuthorization(auth: PlanAuthorization) -> PlanAuthorization:
    with _ISSUED_LOCK:
        _ISSUED[auth.auth_id] = auth
        while len(_ISSUED) > 512:
            _ISSUED.pop(next(iter(_ISSUED)), None)
    return auth


def _issueAuthorization(
    plan: Any,
    *,
    action: str,
    risk: str,
    signals: Tuple[str, ...],
    requires_sandbox: bool,
    tenant_id: str,
    session_key: str,
    policy_version: str = "",
) -> PlanAuthorization:
    auth = PlanAuthorization(
        auth_id=uuid.uuid4().hex,
        plan_digest=str(getattr(plan, "digest", "") or ""),
        action=action,
        risk=risk,
        signals=tuple(signals or ()),
        requires_sandbox=bool(requires_sandbox),
        tenant_id=str(tenant_id or ""),
        session_key=str(session_key or ""),
        policy_version=str(policy_version or ""),
    )
    return _registerAuthorization(auth)


def bindPlanAuthorization(auth: PlanAuthorization):
    """绑定当前请求任务的授权槽（返回 token 供复位）。"""
    return _AUTH_SLOT.set(str(getattr(auth, "auth_id", "") or ""))


def resetPlanAuthorization(token: Any) -> None:
    try:
        _AUTH_SLOT.reset(token)
    except Exception:  # noqa: BLE001 - 复位失败不影响安全（槽本身不产生授权）
        pass


def currentAuthorization() -> Optional[PlanAuthorization]:
    authId = _AUTH_SLOT.get()
    if not authId:
        return None
    with _ISSUED_LOCK:
        return _ISSUED.get(authId)


def isIssuedAuthorization(authId: str) -> bool:
    with _ISSUED_LOCK:
        return bool(authId) and authId in _ISSUED


def authorizationDigest(authId: str) -> str:
    with _ISSUED_LOCK:
        auth = _ISSUED.get(str(authId or ""))
        return auth.plan_digest if auth is not None else ""


def consumeAuthorization(
    plan_digest: str,
    *,
    tenant_id: Optional[str] = None,
    session_key: Optional[str] = None,
) -> Optional[PlanAuthorization]:
    """单次消费当前槽授权：未登记/已用/digest 或租户会话不符一律返回 None。"""
    auth = currentAuthorization()
    if auth is None:
        return None
    if auth.plan_digest != str(plan_digest or ""):
        return None
    if tenant_id is not None and auth.tenant_id != str(tenant_id or ""):
        return None
    if session_key is not None and auth.session_key != str(session_key or ""):
        return None
    with _ISSUED_LOCK:
        if auth.consumed:
            return None
        auth.consumed = True
    return auth


def resetIssuedForTest() -> None:
    with _ISSUED_LOCK:
        _ISSUED.clear()


# ── 纯策略：整批授权 ───────────────────────────────────────────────


_ACTION_STRICTNESS = {"proceed": 0, "require_sandbox": 1, "require_approval": 2}


def _strictestRuntimeDecision(plan: Any, runtime_mode: str) -> Dict[str, Any]:
    from neurova.computer_use import runtime_policy as rp

    strictest: Optional[Dict[str, Any]] = None
    for step in plan.steps():
        decision = rp.decide_desktop(runtime_mode, step.tool)
        if strictest is None or _ACTION_STRICTNESS.get(decision["action"], 0) > _ACTION_STRICTNESS.get(strictest["action"], 0):
            strictest = decision
    return strictest or {"action": "proceed", "risk": "low", "reason": ""}


def authorizePlan(
    plan: Any,
    ctx: AuthorizationContext,
) -> Tuple[Optional[PlanAuthorization], Optional[Dict[str, Any]]]:
    """整批授权（纯函数为主）：返回 (授权凭证, None) 或 (None, 拒绝/待批描述)。"""
    from neurova.computer_use import desktop_policy
    from neurova.computer_use import fast_risk

    policy = desktop_policy.loadPolicy()
    policyVersion = desktop_policy.policyFingerprint(policy)
    foregroundTitle = None
    if isinstance(ctx.extra, dict):
        foregroundTitle = ctx.extra.get("foreground_title")
    policyVerdict = desktop_policy.evaluatePlanPolicy(
        plan, policy=policy, foregroundTitle=foregroundTitle
    )
    if policyVerdict is not None:
        return None, {
            "code": "policy_blocked",
            "message": policyVerdict["message"],
            "policy": policyVerdict,
        }

    if ctx.gate_bypassed:
        auth = _issueAuthorization(
            plan, action="proceed", risk="bypassed", signals=(),
            requires_sandbox=False, tenant_id=ctx.tenant_id,
            session_key=ctx.session_key, policy_version=policyVersion,
        )
        return auth, None

    strictest = _strictestRuntimeDecision(plan, ctx.runtime_mode)
    enabled = ctx.risk_gate_enabled
    if enabled is None:
        enabled = fast_risk.riskGateEnabled()
    risk = fast_risk.assessPlan(plan, modelEffect=ctx.model_effect, enabled=enabled)

    approvalReason = ""
    requiresSandbox = False
    runtimeAction = str(strictest.get("action") or "proceed")
    if runtimeAction == "require_approval":
        approvalReason = "runtime_review"
    elif runtimeAction == "require_sandbox":
        if ctx.active_remote:
            pass  # 已在隔离平面内执行
        elif ctx.pool_available:
            requiresSandbox = True
        else:
            return None, {
                "code": "sandbox_session_required",
                "message": "桌面运行档要求隔离沙箱会话，但当前无活动会话（未领用/未配置会话池）",
                "risk": risk.asDict(),
            }

    if not approvalReason and risk.risky and risk.irreversible:
        if ctx.active_remote:
            pass
        elif ctx.pool_available:
            requiresSandbox = True
        else:
            approvalReason = "risk_irreversible_no_isolation"

    if approvalReason:
        minter = ctx.approval_minter
        if not callable(minter):
            return None, {
                "code": "permission_required",
                "message": "无法发起审批（审批子系统不可用），已拒绝",
                "risk": risk.asDict(),
                "reason": approvalReason,
            }
        try:
            approvalId, _request = minter(plan, risk, approvalReason)
        except Exception as exc:  # noqa: BLE001 - 审批子系统不可用 fail-closed
            return None, {
                "code": "permission_required",
                "message": f"无法发起审批（{exc}），已拒绝",
                "risk": risk.asDict(),
                "reason": approvalReason,
            }
        if not approvalId:
            return None, {
                "code": "permission_required",
                "message": "无法发起审批（审批请求未返回 request_id），已拒绝",
                "risk": risk.asDict(),
                "reason": approvalReason,
            }
        return None, {
            "code": "permission_required",
            "message": f"快模批量待用户批准（审批请求 {approvalId}）",
            "pending_approval": True,
            "approval_id": str(approvalId),
            "risk": risk.asDict(),
            "reason": approvalReason,
        }

    auth = _issueAuthorization(
        plan,
        action="require_sandbox" if requiresSandbox else "proceed",
        risk="risky" if risk.risky else "low",
        signals=risk.signals,
        requires_sandbox=requiresSandbox,
        tenant_id=ctx.tenant_id,
        session_key=ctx.session_key,
        policy_version=policyVersion,
    )
    return auth, None


# ── 生产装配：慢模单工具门（行为等价重构）────────────────────────────


def authorizeSingle(executor: Any, tool_name: str, params: Dict) -> Optional[Dict]:
    """慢模逐工具门（原 `_desktop_runtime_gate` 的等价实现，慢/快同一模块）。"""
    from neurova.computer_use import desktop_policy
    from neurova.computer_use import runtime_policy as rp

    manager = None
    try:
        from neurova.computer_use import get_computer_use_manager

        manager = get_computer_use_manager()
    except Exception:  # noqa: BLE001 - 管理器不可用由 hit_test 按几何缺失处置
        manager = None
    gate = desktop_policy.preDispatchGate(
        tool_name, params, tenantId=_currentTenantId(), manager=manager
    )
    if gate is not None:
        extra = {key: value for key, value in gate.items() if key not in ("code", "message")}
        return executor._gate_refusal(tool_name, gate["code"], gate["message"], **extra)
    if rp.is_gate_bypassed():
        return None
    mode = rp.get_runtime_mode()
    decision = rp.decide_desktop(mode, tool_name)
    action = decision["action"]
    if action == rp.DesktopAction.PROCEED.value:
        return None
    if action == rp.DesktopAction.REQUIRE_SANDBOX.value:
        from neurova.computer_use import get_active_remote_desktop

        if get_active_remote_desktop() is not None:
            return None  # 已在隔离桌面会话中执行
        return executor._gate_refusal(
            tool_name,
            "sandbox_session_required",
            "桌面运行档要求隔离沙箱会话，但当前无活动会话（未领用/未配置会话池）",
            desktop_runtime={"mode": mode, "action": action, "reason": decision["reason"]},
        )
    try:
        from neurova.security.approval_manager import get_approval_manager

        user_id, agent_id = executor._agent_identity()
        req = get_approval_manager().create_approval_request(
            agent_id=agent_id or "",
            user_id=user_id,
            command=f"desktop::{tool_name}",
            description=f"审核模式：agent 请求执行 {tool_name}",
            danger_reason="桌面运行权限=审核模式",
            metadata={
                "kind": "desktop_review",
                "tool_name": tool_name,
                "params": params,
                **executor._approvalRoutingAddress(),
            },
        )
        rid = getattr(req, "request_id", None)
        return executor._gate_refusal(
            tool_name,
            "permission_required",
            f"审核模式：{tool_name} 待用户批准（审批请求 {rid}）",
            pending_approval=True,
            approval_id=rid,
            params=params,
            desktop_runtime={"mode": mode, "action": action, "request_id": rid},
        )
    except Exception as exc:  # noqa: BLE001 — 审批子系统不可用仍 fail-closed
        return executor._gate_refusal(
            tool_name,
            "permission_required",
            f"审核模式：无法发起审批（{exc}），已拒绝",
            desktop_runtime={"mode": mode, "action": action},
        )


# ── 生产装配：快模整批门 ───────────────────────────────────────────


def _currentTenantId() -> str:
    try:
        from neurova.auth.user_group_model import currentUserTenantId

        return str(currentUserTenantId() or "")
    except Exception:  # noqa: BLE001
        return ""


def _makeApprovalMinter(
    executor: Any, toolName: str, params: Dict
) -> Callable[[Any, Any, str], Tuple[str, Any]]:
    """构造审批铸造闭包（metadata 只含 digest 与本地事实，不含模型自述）。"""

    def _mint(plan: Any, risk: Any, reason: str) -> Tuple[str, Any]:
        from neurova.computer_use import runtime_policy as rp
        from neurova.security.approval_manager import get_approval_manager
        from neurova.security.tool_metadata import (
            EXECUTION_FINGERPRINT_KEY,
            executionFingerprint,
        )
        from neurova.tool_layers.computer_tools import describe_computer_action

        user_id, agent_id = executor._agent_identity()
        steps = [
            {
                "index": step.index,
                "role": step.role,
                "action": step.action,
                "tool": step.tool,
                "target": describe_computer_action(step.tool, step.params),
            }
            for step in plan.steps()
        ]
        metadata = {
            "kind": "desktop_review",
            "tool_name": toolName,
            "params": params,
            "plan_digest": plan.digest,
            "risk": risk.asDict() if hasattr(risk, "asDict") else {},
            "risk_reason": reason,
            "steps": steps,
            EXECUTION_FINGERPRINT_KEY: executionFingerprint(toolName, params),
            **executor._approvalRoutingAddress(),
        }
        req = get_approval_manager().create_approval_request(
            agent_id=agent_id or "",
            user_id=user_id,
            command=f"desktop::{toolName}",
            description=(
                f"审核模式：agent 请求执行 {toolName}（{len(plan.steps())} 步）"
                if reason == "runtime_review"
                else f"快模风险门：{toolName} 含不可逆动作且无可用隔离平面（{len(plan.steps())} 步）"
            ),
            danger_reason=(
                "桌面运行权限=审核模式"
                if reason == "runtime_review"
                else "快模风险门：不可逆动作且无可用隔离平面"
            ),
            metadata=metadata,
        )
        rid = getattr(req, "request_id", None)
        if not rid:
            raise RuntimeError("审批请求未返回 request_id")
        return str(rid), req

    return _mint


def fastPlanNeedsSandbox(executor: Any, params: Any) -> bool:
    """预检：本批是否需要在隔离平面执行（供 `_sandbox_scope` 提前领用会话）。

    gate 执行时若已在隔离平面内则 active_remote=True 直接放行；此处只回答
    "运行档或风险路由要求隔离"与否，不创建审批/凭证。
    """
    from neurova.computer_use import fast_batch, fast_risk, mode_resolver
    from neurova.computer_use import runtime_policy as rp

    if rp.is_gate_bypassed():
        return False
    tenantId = _currentTenantId()
    decision = mode_resolver.resolveComputerUseMode(
        agent=getattr(executor, "_agent", None), tenantId=tenantId
    )
    if decision.mode != "fast" or not decision.eligible:
        return False
    try:
        plan = fast_batch.validateFastPlan(
            params,
            sessionKey=executor._somSessionKey(),
            maxFollowups=decision.max_followups,
        )
    except Exception:  # noqa: BLE001 - 非法计划交给 gate 结构化拒绝，不据此领沙箱
        return False
    strictest = _strictestRuntimeDecision(plan, rp.get_runtime_mode())
    if strictest.get("action") == "require_sandbox":
        return True
    if strictest.get("action") == "require_approval":
        return False
    risk = fast_risk.assessPlan(plan)
    return bool(risk.risky and risk.irreversible)


def gateFastPlan(
    executor: Any, toolName: str, params: Dict
) -> Tuple[Optional[PlanAuthorization], Optional[Dict[str, Any]]]:
    """`_execute_builtin_tool` 的唯一快模授权入口（模式门+整批校验+授权+槽凭证）。"""
    from neurova.computer_use import fast_batch, mode_exposure, mode_resolver
    from neurova.computer_use import runtime_policy as rp
    from neurova.computer_use.fast_batch import FastPlanError

    tenantId = _currentTenantId()
    decision = mode_resolver.resolveComputerUseMode(
        agent=getattr(executor, "_agent", None), tenantId=tenantId
    )
    sessionKey = executor._somSessionKey()
    if decision.mode != "fast" or not decision.eligible:
        refusal = mode_exposure.fastExecutionRefusal(
            decision=decision, agent=getattr(executor, "_agent", None), tenantId=tenantId
        )
        return None, refusal

    try:
        plan = fast_batch.validateFastPlan(
            params, sessionKey=sessionKey, maxFollowups=decision.max_followups
        )
    except FastPlanError as exc:
        refusal = executor._gate_refusal(
            toolName,
            exc.refusal_code,
            str(exc),
            step_index=exc.step_index,
            anchor=exc.anchor,
            followup_index=exc.followup_index,
            mode=decision.mode,
            mode_reason=decision.reason,
        )
        return None, refusal

    from neurova.computer_use import get_active_remote_desktop
    from neurova.computer_use.session_pool import get_default_desktop_pool

    runtime_mode = rp.get_runtime_mode()
    foregroundTitle = None
    try:
        from neurova.computer_use import user_activity

        foregroundTitle = user_activity.foregroundWindowTitle()
    except Exception:  # noqa: BLE001 - 标题未知时策略按 app_unverifiable 处置
        foregroundTitle = None
    ctx = AuthorizationContext(
        runtime_mode=runtime_mode,
        gate_bypassed=rp.is_gate_bypassed(),
        active_remote=get_active_remote_desktop() is not None,
        pool_available=get_default_desktop_pool() is not None,
        tenant_id=tenantId,
        session_key=sessionKey,
        approval_minter=_makeApprovalMinter(executor, toolName, params),
        extra={"foreground_title": foregroundTitle},
    )
    auth, refusal = authorizePlan(plan, ctx)
    if refusal is not None:
        extra: Dict[str, Any] = {
            "plan_digest": plan.digest,
            "risk": refusal.get("risk"),
        }
        if refusal.get("policy") is not None:
            extra["policy"] = refusal.get("policy")
        if refusal.get("pending_approval"):
            extra.update(
                pending_approval=True,
                approval_id=refusal.get("approval_id"),
                params=params,
                desktop_runtime={
                    "mode": runtime_mode,
                    "action": "require_approval",
                    "reason": refusal.get("reason", ""),
                },
            )
        out = executor._gate_refusal(toolName, refusal["code"], refusal["message"], **extra)
        return None, out
    return auth, None
