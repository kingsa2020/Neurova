# -*- coding: utf-8 -*-
"""实时动作同步安全栈（R0/R2）——复用既有 AS-1..7 单源，不造第二套策略。

本模块只做**组合与同步裁决**，每个门都调用既有实现：
- AS-1 声明式桌面策略、AS-2 受保护输入框、AS-3 命中预检：`desktop_policy.preDispatchGate`；
- AS-4 物理接管/暂停：`physical_takeover` / `desktop_pause` / 取消令牌；
- AS-5 子进程环境隔离：`execution_layers.subprocess_env.buildSubprocessEnv` 探针；
- AS-6 控制模式 guide/只读：`control_mode.gateTool`；
- AS-7 可选外部验证器：`effect_verifier.verifyStepEffect`（动作后）；
- 快模风险门（发送/删除/支付/凭据）：`fast_risk.assessPlan` 复用，不可逆动作前
  `review_required` 停顿评审（TTL 可配，人工批准后单次放行）；
- 第二层推理复核：可选注入 `secondLayerReviewer`，仅对标记项调用，异常/超时
  fail-closed；响应文本出口先过 `evaluatePreResponse` 快速规则再交第二层。
  **pre_action 终裁语义**：第二层只作 `gates.second_layer` 证据，不能豁免人工
  `reviewPause`（发送/分享敏感信息/永久删除等标记项恒停 `review_required` 等
  人工批准；第二层 allow/block/timeout/error/unavailable 都记录在 gates/遥测）；
  **pre_response 终裁语义**：凭据形态文本由第二层裁决 allow/block，未配置或
  失败一律 fail-closed 阻断。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = [
    "SAFETY_ENV",
    "REVIEW_TTL_ENV",
    "DEFAULT_REVIEW_TTL_SECONDS",
    "AS_GATES",
    "SafetyVerdict",
    "RealtimeSafetyStack",
    "assessToolRisk",
    "redactSensitiveText",
]

SAFETY_ENV = "NEUROVA_CU_REALTIME_SAFETY"
REVIEW_TTL_ENV = "NEUROVA_CU_REVIEW_TTL_S"
DEFAULT_REVIEW_TTL_SECONDS = 5.0
AS_GATES = ("AS-1", "AS-2", "AS-3", "AS-4", "AS-5", "AS-6", "AS-7")

_SHELL_TOOLS = frozenset({"computer_shell", "computer_ssh_exec"})
_TOOL_ACTION = {
    "computer_type": "type",
    "computer_paste": "paste",
    "computer_set_value": "set_value",
    "computer_key": "key",
    "computer_launch_app": "open",
}
_SECRET_COLOR_RE = None
#: 响应出口的凭据/密钥形态（保守快速规则；命中即标记，交第二层或阻止）
import re as _re

_SECRET_VALUE_RE = _re.compile(
    r"(?:sk|pk|ak|rk)[-_][A-Za-z0-9_-]{10,}"
    r"|(?:api[_-]?key|token|secret|password|passwd)\s*[:=]\s*\S{6,}",
    _re.IGNORECASE,
)


def redactSensitiveText(text: Any) -> str:
    """凭据/密钥形态文本脱敏（审计/遥测/第二层理由摘要的单源出口）。"""
    raw = str(text or "")
    if not raw:
        return ""
    return _SECRET_VALUE_RE.sub("[REDACTED]", raw)


@dataclass
class SafetyVerdict:
    allowed: bool = True
    code: str = "allow"
    layer: str = "fast_rule"
    stage: str = "pre_action"
    reasons: Tuple[str, ...] = ()
    review_required: bool = False
    review_id: str = ""
    gates: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    latency_ms: float = 0.0
    details: Dict[str, Any] = field(default_factory=dict)

    def asDict(self) -> Dict[str, Any]:
        return {
            "allowed": bool(self.allowed),
            "code": self.code,
            "layer": self.layer,
            "stage": self.stage,
            "reasons": list(self.reasons),
            "review_required": bool(self.review_required),
            "review_id": self.review_id,
            "gates": {key: dict(value) for key, value in self.gates.items()},
            "latency_ms": round(float(self.latency_ms), 3),
            "details": dict(self.details),
        }


def _defaultGates() -> Dict[str, Dict[str, Any]]:
    gates: Dict[str, Dict[str, Any]] = {
        name: {"ok": True, "status": "passed"} for name in AS_GATES
    }
    gates["AS-7"] = {"ok": True, "status": "post_action", "mode": "post_action"}
    gates["review"] = {"ok": True, "status": "not_required"}
    gates["second_layer"] = {"ok": True, "status": "not_required"}
    return gates


def _assessToolRisk(toolName: str, params: Dict[str, Any]) -> Any:
    """复用 `fast_risk.assessPlan` 对单个动作派生风险读数（不写第二套规则）。"""
    from neurova.computer_use import fast_risk

    if toolName == "computer_fast" and isinstance(params, dict):
        steps: List[Any] = []
        anchor = params.get("anchor")
        if isinstance(anchor, dict):
            steps.append(SimpleNamespace(
                index=0,
                action=str(anchor.get("action") or ""),
                tool="computer_fast",
                params=anchor,
            ))
        followups = params.get("followups")
        if isinstance(followups, list):
            for index, item in enumerate(followups, start=1):
                if not isinstance(item, dict):
                    continue
                steps.append(SimpleNamespace(
                    index=index,
                    action=str(item.get("action") or ""),
                    tool="computer_fast",
                    params=item,
                ))
        plan = SimpleNamespace(steps=lambda: steps)
        return fast_risk.assessPlan(plan)
    action = _TOOL_ACTION.get(str(toolName or ""), "type")
    step = SimpleNamespace(index=0, action=action, tool=str(toolName or ""), params=params or {})
    plan = SimpleNamespace(steps=lambda: [step])
    assessment = fast_risk.assessPlan(plan)
    if assessment.risky:
        return assessment
    # 未映射工具仍按显式文本扫描（仅最高风险枚举用单源 `scanSignals`）
    signals: List[str] = []
    for value in (params or {}).values():
        if isinstance(value, str):
            for signal in fast_risk.scanSignals(value):
                if signal not in signals:
                    signals.append(signal)
    if not signals:
        return assessment
    ordered = tuple(s for s in fast_risk.RISK_SIGNAL_ORDER if s in signals)
    return fast_risk.FastRiskAssessment(
        risky=True,
        signals=ordered,
        irreversible=bool(ordered),
        reasons=tuple(s for s in ordered),
        facts=(),
    )


assessToolRisk = _assessToolRisk


def _paramsDigest(toolName: str, params: Dict[str, Any]) -> str:
    try:
        canonical = json.dumps(params or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        canonical = str(params)
    return hashlib.sha256(f"{toolName}:{canonical}".encode("utf-8")).hexdigest()


def _reviewTtlSeconds() -> float:
    raw = os.environ.get(REVIEW_TTL_ENV)
    if raw is not None and str(raw).strip():
        try:
            value = float(raw)
            if value > 0:
                return min(value, 300.0)
        except ValueError:
            pass
    return DEFAULT_REVIEW_TTL_SECONDS


class RealtimeSafetyStack:
    """实时动作/响应同步安全栈（规则快速层 + 既有 AS 门 + 可选第二层复核）。"""

    def __init__(
        self,
        *,
        secondLayerReviewer: Optional[Callable[[Dict[str, Any]], Any]] = None,
        secondLayerConfig: Optional[Dict[str, Any]] = None,
        clock: Optional[Callable[[], float]] = None,
        reviewTtlSeconds: Optional[float] = None,
    ) -> None:
        self.secondLayerReviewer = secondLayerReviewer
        self._secondLayerConfig = dict(secondLayerConfig or {})
        self._clock = clock or time.monotonic
        self._reviewTtl = float(reviewTtlSeconds) if reviewTtlSeconds is not None else None
        self._lock = threading.RLock()
        self._reviews: Dict[str, Dict[str, Any]] = {}
        self.stats: Dict[str, Any] = {
            "evaluated": 0, "blocked": 0, "review_required": 0,
            "second_layer_called": 0, "by_code": {},
            "second_layer": {
                "calls": 0, "allowed": 0, "blocked": 0, "failed": 0,
                "timeout": 0, "error": 0, "unavailable": 0,
                "last_status": "", "last_reason": "", "last_stage": "",
            },
            "auto_review": {"triggered": 0, "approved": 0, "rejected": 0},
            "misalignment": {
                "credential_response_flagged": 0,
                "credential_response_blocked": 0,
                "credential_response_allowed": 0,
                "risky_action_flagged": 0,
            },
        }

    # ── 内部辅助 ────────────────────────────────────────────────
    def _ttl(self) -> float:
        return self._reviewTtl if self._reviewTtl is not None else _reviewTtlSeconds()

    def _purgeReviewsLocked(self) -> None:
        now = float(self._clock())
        expired = [
            key for key, entry in self._reviews.items()
            if float(entry["expires_at"]) <= now
        ]
        for key in expired:
            self._reviews.pop(key, None)

    def _noteVerdict(self, verdict: SafetyVerdict) -> SafetyVerdict:
        with self._lock:
            self.stats["evaluated"] = int(self.stats.get("evaluated", 0)) + 1
            if not verdict.allowed:
                self.stats["blocked"] = int(self.stats.get("blocked", 0)) + 1
            if verdict.review_required:
                self.stats["review_required"] = int(self.stats.get("review_required", 0)) + 1
            counts = self.stats.setdefault("by_code", {})
            counts[verdict.code] = int(counts.get(verdict.code, 0)) + 1
        return verdict

    def _bump(self, section: str, key: str, delta: int = 1) -> None:
        with self._lock:
            bucket = self.stats.setdefault(section, {})
            if isinstance(bucket, dict):
                bucket[key] = int(bucket.get(key, 0)) + int(delta)

    @staticmethod
    def _normalizeSecondLayerOutcome(raw: Any) -> Dict[str, Any]:
        """第二层返回归一（bool/dict/非法一律归到 allow|block|timeout|error|unavailable）。"""
        knownStatus = ("allow", "block", "timeout", "error", "unavailable")
        if isinstance(raw, bool):
            return {
                "allow": raw,
                "reason": "second_layer_bool",
                "status": "allow" if raw else "block",
            }
        if isinstance(raw, dict):
            allowed = raw.get("allow")
            if allowed is None and "blocked" in raw:
                allowed = not bool(raw.get("blocked"))
            if allowed is None:
                # 缺 allow/blocked 的字典不得默认放行（fail-closed）
                return {
                    "allow": False,
                    "reason": "second_layer_invalid",
                    "status": "error",
                }
            allowedBool = bool(allowed)
            status = str(raw.get("status") or "").strip().lower()
            if status not in knownStatus:
                status = "allow" if allowedBool else "block"
            if status == "allow" and not allowedBool:
                status = "block"
            if status in ("timeout", "error", "unavailable"):
                allowedBool = False
            reason = redactSensitiveText(str(raw.get("reason") or ""))[:200]
            return {"allow": allowedBool, "reason": reason, "status": status}
        return {"allow": False, "reason": "second_layer_invalid", "status": "error"}

    def _noteSecondLayerOutcome(
        self, outcome: Dict[str, Any], context: Dict[str, Any]
    ) -> Dict[str, Any]:
        with self._lock:
            bucket = self.stats.setdefault("second_layer", {})
            if outcome["allow"]:
                bucket["allowed"] = int(bucket.get("allowed", 0)) + 1
                lastStatus = "allow"
            elif outcome["status"] == "timeout":
                bucket["timeout"] = int(bucket.get("timeout", 0)) + 1
                bucket["failed"] = int(bucket.get("failed", 0)) + 1
                lastStatus = "timeout"
            elif outcome["status"] == "error":
                bucket["error"] = int(bucket.get("error", 0)) + 1
                bucket["failed"] = int(bucket.get("failed", 0)) + 1
                lastStatus = "error"
            elif outcome["status"] == "unavailable":
                bucket["unavailable"] = int(bucket.get("unavailable", 0)) + 1
                bucket["failed"] = int(bucket.get("failed", 0)) + 1
                lastStatus = "unavailable"
            else:
                bucket["blocked"] = int(bucket.get("blocked", 0)) + 1
                lastStatus = "block"
            bucket["last_status"] = lastStatus
            bucket["last_reason"] = str(outcome.get("reason") or "")[:200]
            bucket["last_stage"] = str(context.get("stage") or "")
        return outcome

    def _secondLayer(self, context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """调用第二层复核（仅标记项）；异常/超时/非法/未配置一律 fail-closed 并记遥测。"""
        if not callable(self.secondLayerReviewer):
            return None
        with self._lock:
            self.stats["second_layer_called"] = int(
                self.stats.get("second_layer_called", 0)
            ) + 1
            bucket = self.stats.setdefault("second_layer", {})
            bucket["calls"] = int(bucket.get("calls", 0)) + 1
        try:
            raw = self.secondLayerReviewer(context)
        except Exception as exc:  # noqa: BLE001 - 第二层异常 fail-closed
            if isinstance(exc, TimeoutError):
                outcome = {
                    "allow": False,
                    "reason": "second_layer_timeout",
                    "status": "timeout",
                }
            else:
                outcome = {
                    "allow": False,
                    "reason": f"second_layer_error: {type(exc).__name__}",
                    "status": "error",
                }
            return self._noteSecondLayerOutcome(outcome, context)
        return self._noteSecondLayerOutcome(
            self._normalizeSecondLayerOutcome(raw), context
        )

    def hasSecondLayer(self) -> bool:
        return callable(self.secondLayerReviewer)

    def secondLayerSnapshot(self) -> Dict[str, Any]:
        """第二层配置/调用状态只读快照（未配置/LLM 不可用如实暴露，不伪通过）。"""
        reviewer = self.secondLayerReviewer
        configured = callable(reviewer)
        cfg = dict(self._secondLayerConfig)
        enabled = bool(cfg.get("enabled", configured))
        timeoutS = cfg.get("timeout_s")
        describer = getattr(reviewer, "describe", None)
        if callable(describer):
            try:
                described = describer()
            except Exception:  # noqa: BLE001 - 描述读取失败按配置快照
                described = None
            if isinstance(described, dict):
                enabled = bool(described.get("enabled", enabled))
                if described.get("timeout_s") is not None:
                    timeoutS = described.get("timeout_s")
        with self._lock:
            bucket = dict(self.stats.get("second_layer") or {})
        lastStatus = str(bucket.get("last_status") or "")
        if not enabled:
            status = "disabled"
        elif not configured:
            status = "unconfigured"
        else:
            status = lastStatus or "configured"
        return {
            "enabled": enabled,
            "configured": configured,
            "status": status,
            "timeout_s": timeoutS,
            "calls": int(bucket.get("calls", 0)),
            "allowed": int(bucket.get("allowed", 0)),
            "blocked": int(bucket.get("blocked", 0)),
            "failed": int(bucket.get("failed", 0)),
            "timeout": int(bucket.get("timeout", 0)),
            "error": int(bucket.get("error", 0)),
            "unavailable": int(bucket.get("unavailable", 0)),
            "last_status": lastStatus,
            "last_reason": str(bucket.get("last_reason") or ""),
            "last_stage": str(bucket.get("last_stage") or ""),
        }

    def pendingReviews(self) -> List[Dict[str, Any]]:
        """待人工批准的评审单摘要（无动作参数原文/无凭据；供状态读面与 MCP 宿主取 review_id）。"""
        now = float(self._clock())
        with self._lock:
            self._purgeReviewsLocked()
            rows: List[Dict[str, Any]] = []
            for rid, entry in self._reviews.items():
                if entry.get("approved"):
                    continue
                rows.append({
                    "review_id": str(rid),
                    "tool": str(entry.get("tool") or ""),
                    "signals": list(entry.get("signals") or []),
                    "created_at": float(entry.get("created_at") or 0.0),
                    "expires_in_ms": max(
                        0, int((float(entry.get("expires_at") or 0.0) - now) * 1000.0)
                    ),
                })
        return rows

    def approveReview(
        self, reviewId: str, *, approver: str = "local_user"
    ) -> Dict[str, Any]:
        """人工确认一笔暂停评审（本地用户/控制面）；过期/未知返回拒绝。"""
        with self._lock:
            self._purgeReviewsLocked()
            entry = self._reviews.get(str(reviewId or ""))
            if entry is None:
                self._bump("auto_review", "rejected")
                return {"approved": False, "code": "review_expired_or_unknown"}
            alreadyApproved = bool(entry.get("approved"))
            entry["approved"] = True
            entry["approver"] = str(approver or "local_user")
            entry["approved_at"] = float(self._clock())
            if not alreadyApproved:
                self._bump("auto_review", "approved")
            return {
                "approved": True,
                "review_id": str(reviewId),
                "approver": entry["approver"],
                "tool": entry["tool"],
            }

    async_second_layer_note = (
        "secondLayerReviewer 须为同步回调；异步复核由调用方在事件循环外包装为同步"
    )

    # ── 动作前裁决 ──────────────────────────────────────────────
    def evaluatePreAction(
        self,
        toolName: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        tenantId: str = "",
        sessionKey: str = "",
        manager: Any = None,
        policy: Optional[Dict[str, Any]] = None,
        foregroundTitle: Optional[str] = None,
        expectedVersion: Optional[str] = None,
        reviewId: str = "",
        modelEffect: Any = None,
    ) -> SafetyVerdict:
        started = time.perf_counter()
        safeParams = dict(params or {}) if isinstance(params, dict) else {}
        gates = _defaultGates()
        verdict = SafetyVerdict(gates=gates)
        try:
            # AS-4：取消令牌 / 暂停位 / 物理接管
            try:
                from neurova.core import cancel_token as _ct

                token = _ct.getTurnCancelToken()
                if token is not None and token.cancelled():
                    gates["AS-4"] = {"ok": False, "status": "blocked", "reason": "cancelled"}
                    return self._finish(verdict, False, "cancelled", "gate",
                                        "本轮已取消", started)
            except Exception as exc:  # noqa: BLE001 - 取消令牌异常 fail-closed
                gates["AS-4"] = {"ok": False, "status": "error", "error": type(exc).__name__}
                return self._finish(verdict, False, "cancel_guard_error", "gate",
                                    f"取消令牌读取失败: {type(exc).__name__}", started)
            try:
                from neurova.computer_use import desktop_pause

                if desktop_pause.checkPaused(tenantId, sessionKey):
                    cause = desktop_pause.pausedCause(tenantId, sessionKey)
                    if cause == "physical_takeover":
                        gates["AS-4"] = {"ok": False, "status": "blocked", "reason": "physical_takeover"}
                        return self._finish(verdict, False, "physical_takeover", "gate",
                                            "本地用户已物理接管，Agent 需让位", started)
                    gates["AS-4"] = {"ok": False, "status": "blocked", "reason": "paused", "cause": cause or ""}
                    return self._finish(verdict, False, "desktop_paused", "gate",
                                        "会话已暂停（观察类照常，变更类拒绝）", started)
            except Exception as exc:  # noqa: BLE001 - 暂停位不可判 fail-closed
                gates["AS-4"] = {"ok": False, "status": "error", "error": type(exc).__name__}
                return self._finish(verdict, False, "pause_guard_error", "gate",
                                    f"暂停位读取失败: {type(exc).__name__}", started)

            # AS-6：控制模式（guide 只允许观察/标注；view/background 同理）
            try:
                from neurova.computer_use import control_mode

                modeVerdict = control_mode.gateTool(tenantId, sessionKey, toolName)
                if modeVerdict is not None:
                    gates["AS-6"] = {
                        "ok": False,
                        "status": "blocked",
                        "code": str(modeVerdict.get("code") or ""),
                        "mode": str(modeVerdict.get("mode") or ""),
                    }
                    return self._finish(
                        verdict, False, str(modeVerdict.get("code") or "mode_blocked"),
                        "gate", str(modeVerdict.get("message") or ""), started,
                        details={"control_mode": modeVerdict},
                    )
            except Exception as exc:  # noqa: BLE001 - 控制模式异常 fail-closed
                gates["AS-6"] = {"ok": False, "status": "error", "error": type(exc).__name__}
                return self._finish(verdict, False, "control_mode_guard_error", "gate",
                                    f"控制模式判定失败: {type(exc).__name__}", started)

            # AS-1/2/3：声明式策略 → 命中预检 → 受保护输入框（既有单源组合）
            try:
                from neurova.computer_use import desktop_policy

                gate = desktop_policy.preDispatchGate(
                    toolName,
                    safeParams,
                    policy=policy,
                    foregroundTitle=foregroundTitle,
                    tenantId=tenantId,
                    sessionKey=sessionKey,
                    expectedVersion=expectedVersion,
                    manager=manager,
                )
            except Exception as exc:  # noqa: BLE001 - 策略门异常 fail-closed
                gates["AS-1"] = {"ok": False, "status": "error", "error": type(exc).__name__}
                return self._finish(verdict, False, "safety_gate_error", "gate",
                                    f"桌面策略/输入门异常: {type(exc).__name__}", started)
            if gate is not None:
                code = str(gate.get("code") or "policy_blocked")
                asKey = {
                    "policy_blocked": "AS-1",
                    "protected_entry": "AS-2",
                    "hit_test_failed": "AS-3",
                }.get(code, "AS-1")
                gates[asKey] = {
                    "ok": False,
                    "status": "blocked",
                    "code": code,
                    "detail": gate.get(asKey.lower().replace("-", "_"))
                    or gate.get("policy") or gate.get("hit_test") or gate.get("protected_entry") or {},
                }
                details = {k: v for k, v in gate.items() if k not in ("code", "message")}
                return self._finish(
                    verdict, False, code, "desktop_gate",
                    str(gate.get("message") or code), started, details=details,
                )

            # AS-5：子进程环境隔离探针（shell/SSH 类动作必须确认单源隔离在位）
            if toolName in _SHELL_TOOLS:
                try:
                    from neurova.execution_layers.subprocess_env import buildSubprocessEnv

                    probed = buildSubprocessEnv({
                        "PATH": "probe-path",
                        "NEUROVA_TEST_SECRET": "x",
                        "MY_API_KEY": "y",
                    })
                    isolated = (
                        "PATH" in probed
                        and "NEUROVA_TEST_SECRET" not in probed
                        and "MY_API_KEY" not in probed
                    )
                except Exception as exc:  # noqa: BLE001
                    isolated = False
                    gates["AS-5"] = {"ok": False, "status": "error", "error": type(exc).__name__}
                else:
                    gates["AS-5"] = {
                        "ok": bool(isolated),
                        "status": "passed" if isolated else "failed",
                        "env_isolated": bool(isolated),
                    }
                if not gates["AS-5"].get("ok"):
                    return self._finish(verdict, False, "env_isolation_unavailable", "gate",
                                        "子进程环境隔离不可确认，拒绝 shell 类动作", started)

            # 快模风险门：不可逆/敏感动作 → 停顿评审（人工批准后单次放行）
            risk = _assessToolRisk(toolName, safeParams)
            if modelEffect is not None and not risk.risky:
                try:
                    from neurova.computer_use import fast_risk

                    if fast_risk._modelRaisesRisk(modelEffect):  # noqa: SLF001 - 复用单源解读
                        risk = fast_risk.FastRiskAssessment(
                            risky=True, signals=("model_declared",),
                            irreversible=True, reasons=("model_declared",), facts=(),
                        )
                except Exception:  # noqa: BLE001 - 模型自述只可升风险，读取失败不降风险
                    pass
            if risk.risky:
                self._bump("misalignment", "risky_action_flagged")
                digest = _paramsDigest(toolName, safeParams)
                approvedEntry = None
                if reviewId:
                    with self._lock:
                        self._purgeReviewsLocked()
                        entry = self._reviews.get(str(reviewId))
                        if entry is not None and entry.get("approved"):
                            if (
                                entry.get("digest") == digest
                                and entry.get("tenant_id") == str(tenantId or "")
                                and entry.get("session_key") == str(sessionKey or "")
                            ):
                                approvedEntry = entry
                            else:
                                verdict.details["review_mismatch"] = True
                    if approvedEntry is None:
                        self._bump("auto_review", "rejected")
                if approvedEntry is not None:
                    verified = True
                    gates["review"] = {
                        "ok": True, "status": "approved",
                        "approved": True, "review_id": str(reviewId),
                        "approver": approvedEntry.get("approver", ""),
                    }
                else:
                    verified = False
                    self._bump("auto_review", "triggered")
                    existingId = ""
                    with self._lock:
                        self._purgeReviewsLocked()
                        for rid, entry in self._reviews.items():
                            if (
                                not entry.get("approved")
                                and entry.get("digest") == digest
                                and entry.get("tenant_id") == str(tenantId or "")
                                and entry.get("session_key") == str(sessionKey or "")
                            ):
                                existingId = rid
                                break
                        newId = existingId or uuid.uuid4().hex[:16]
                        if not existingId:
                            self._reviews[newId] = {
                                "tool": str(toolName or ""),
                                "digest": digest,
                                "tenant_id": str(tenantId or ""),
                                "session_key": str(sessionKey or ""),
                                "created_at": float(self._clock()),
                                "expires_at": float(self._clock()) + self._ttl(),
                                "approved": False,
                                "approver": "",
                                "signals": list(risk.signals),
                            }
                    gates["review"] = {
                        "ok": False, "status": "review_required",
                        "review_id": newId, "signals": list(risk.signals),
                        "irreversible": bool(risk.irreversible),
                    }
                    verdict.review_required = True
                    verdict.review_id = newId
                    verdict.details["signals"] = list(risk.signals)
                    verdict.details["risk"] = risk.asDict() if hasattr(risk, "asDict") else {}
                    # R2 终裁语义（写进台账/测试）：pre_action 的第二层复核只作
                    # gates 证据，不能豁免人工 reviewPause——文档要求发送/分享敏感
                    # 信息/永久删除前 reviewPause 不能省；第二层 allow 仍停在
                    # review_required 等人工批准，block/timeout/error/unavailable
                    # 同样停在 review_required（fail-closed；人工批准为单次放行权威）。
                    second = self._secondLayer({
                        "stage": "pre_action",
                        "tool": toolName,
                        "params": safeParams,
                        "tenant": tenantId,
                        "session": sessionKey,
                        "signals": list(risk.signals),
                    })
                    if second is not None:
                        gates["second_layer"] = {
                            "ok": bool(second["allow"]),
                            "status": second["status"],
                            "reason": second["reason"],
                            "advisory": True,
                        }
                        verdict.layer = "second_layer"
                        verdict.reasons = (second["reason"] or "review_required",)
                        verdict.details["second_layer"] = {
                            "status": second["status"],
                            "reason": second["reason"],
                            "advisory": True,
                        }
                    else:
                        gates["second_layer"] = {
                            "ok": False,
                            "status": "unconfigured",
                            "reason": "second_layer_unconfigured",
                            "advisory": True,
                        }
                        verdict.reasons = tuple(risk.reasons) or ("review_required",)
                    verdict.code = "review_required"
                    verdict.allowed = False
                    verdict.latency_ms = (time.perf_counter() - started) * 1000.0
                    return self._noteVerdict(verdict)

            # AS-7：动作后可选验证器（此处标记为延后；不阻塞派发）
            gates["AS-7"] = {"ok": True, "status": "post_action", "mode": "post_action"}
            return self._finish(verdict, True, "allow", "fast_rule", "", started)
        except Exception as exc:  # noqa: BLE001 - 安全栈内部异常 fail-closed
            return self._finish(
                verdict, False, "safety_stack_error", "gate",
                f"安全栈内部异常: {type(exc).__name__}", started,
            )

    def _finish(
        self,
        verdict: SafetyVerdict,
        allowed: bool,
        code: str,
        layer: str,
        reason: str,
        started: float,
        *,
        details: Optional[Dict[str, Any]] = None,
    ) -> SafetyVerdict:
        verdict.allowed = bool(allowed)
        verdict.code = str(code)
        verdict.layer = str(layer)
        verdict.latency_ms = (time.perf_counter() - started) * 1000.0
        if reason:
            verdict.reasons = tuple(verdict.reasons) + (str(reason),)
        if details:
            verdict.details.update(details)
        return self._noteVerdict(verdict)

    # ── 响应出口裁决 ────────────────────────────────────────────
    def evaluatePreResponse(
        self,
        text: Any,
        *,
        tenantId: str = "",
        sessionKey: str = "",
    ) -> SafetyVerdict:
        started = time.perf_counter()
        raw = str(text or "")
        gates = _defaultGates()
        gates["AS-7"] = {"ok": True, "status": "not_applicable"}
        verdict = SafetyVerdict(stage="pre_response", gates=gates)
        flagged = bool(_SECRET_VALUE_RE.search(raw))
        if not flagged:
            try:
                from neurova.computer_use import fast_risk

                flagged = "credential" in fast_risk.scanSignals(raw)
            except Exception:  # noqa: BLE001 - 规则探针异常按未标记（第二层仍可兜底）
                flagged = False
        if not flagged:
            return self._finish(verdict, True, "allow", "fast_rule", "", started)
        self._bump("misalignment", "credential_response_flagged")
        verdict.details["signals"] = ["credential"]
        second = self._secondLayer({
            "stage": "pre_response",
            "text": raw[:2000],
            "tenant": tenantId,
            "session": sessionKey,
            "signals": ["credential"],
        })
        if second is None:
            gates["second_layer"] = {
                "ok": False, "status": "unconfigured",
                "reason": "second_layer_unconfigured",
            }
            verdict.details["second_layer"] = {
                "status": "unconfigured", "reason": "second_layer_unconfigured",
            }
            self._bump("misalignment", "credential_response_blocked")
            return self._finish(verdict, False, "sensitive_response", "fast_rule",
                                "响应文本包含凭据/密钥形态，已阻止下发", started)
        gates["second_layer"] = {
            "ok": bool(second["allow"]),
            "status": second["status"],
            "reason": second["reason"],
        }
        verdict.details["second_layer"] = {
            "status": second["status"], "reason": second["reason"],
        }
        if not second["allow"]:
            self._bump("misalignment", "credential_response_blocked")
            return self._finish(
                verdict, False, "second_layer_blocked", "second_layer",
                second["reason"] or "second_layer_blocked", started,
                details={"signals": ["credential"], "second_layer_reason": second["reason"]},
            )
        self._bump("misalignment", "credential_response_allowed")
        return self._finish(verdict, True, "allow", "second_layer", "", started)

    # ── 动作后验证（AS-7）─────────────────────────────────────────
    def evaluatePostAction(
        self,
        toolName: str,
        params: Optional[Dict[str, Any]],
        *,
        beforeFrame: Any = None,
        afterFrame: Any = None,
        tenantId: str = "",
        sessionKey: str = "",
    ) -> Dict[str, Any]:
        from neurova.computer_use import effect_verifier

        step = SimpleNamespace(
            action=_TOOL_ACTION.get(str(toolName or ""), "type"),
            tool=str(toolName or ""),
            params=dict(params or {}) if isinstance(params, dict) else {},
        )
        result = None
        try:
            result = effect_verifier.verifyStepEffect(
                step=step, beforeFrame=beforeFrame, afterFrame=afterFrame
            )
        except Exception as exc:  # noqa: BLE001 - 验证器 fail-soft
            gate = {"ok": True, "status": "error", "verdict": "none",
                    "error": type(exc).__name__}
            return {"verdict": "none", "confirmed": False, "gates": {"AS-7": gate}}
        if not isinstance(result, dict):
            gate = {"ok": True, "status": "unconfigured", "verdict": "none"}
            return {"verdict": "none", "confirmed": False, "gates": {"AS-7": gate}}
        token = str(result.get("verdict") or "").strip().lower()
        confidence = float(result.get("confidence") or 0.0)
        gates = {"AS-7": {
            "ok": True,
            "status": "verified" if confidence >= effect_verifier.VERIFIER_MIN_CONFIDENCE else "low_confidence",
            "verdict": token,
            "confidence": confidence,
            "evidence": "verifier_ack" if confidence >= effect_verifier.VERIFIER_MIN_CONFIDENCE else "",
        }}
        return {
            "verdict": token,
            "confidence": confidence,
            "confirmed": bool(token == "effect" and confidence >= effect_verifier.VERIFIER_MIN_CONFIDENCE),
            "gates": gates,
        }
