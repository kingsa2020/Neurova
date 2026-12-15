# -*- coding: utf-8 -*-
"""PHL-P1 决策门：只在高失败概率且置信已测时拦下一轮工具调用。

默认 off（``NEUROVA_PHL_GATES`` 未设/非法），不改旧门控行为：
- off：不装配；
- shadow：装配但永远 BYPASS（只进入门控链，便于 A/B 观察）；
- on：历史失败概率 ≤0.35 且样本≥3 时 INTERRUPT_AND_CONTINUE，提示换路/先澄清。
无历史/样本不足/概率无法判定一律 BYPASS，不拿 0.5 猜。
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Mapping, Optional

from neurova.agent.gates import StopAction, StopDecision, StopGate
from neurova.core.logger import get_logger

logger = get_logger(__name__)

ENV_GATES = "NEUROVA_PHL_GATES"
#: shadow/on 决策落 `ontology_decisions` 的显式开关（默认关，避免每门一次写）。
ENV_DECISION_LEDGER = "NEUROVA_PHL_DECISION_LEDGER"
FAILURE_CEILING = 0.35
GATE_NAME = "phl_prediction"


def decisionLedgerEnabled() -> bool:
    raw = str(os.environ.get(ENV_DECISION_LEDGER) or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _decisionLedgerRecorder(
    agentId: str = "", tenantId: str = ""
) -> Callable[[Dict[str, Any]], None]:
    """把门决策写进既有 `ontology_decisions`（问责台账，不新建第二套存储）。"""

    def _record(payload: Dict[str, Any]) -> None:
        from neurova.knowledge.foundation import get_knowledge_fact_store
        from neurova.knowledge.ontology.decision_ledger import DecisionLedger

        confidence = float(payload.get("confidence") or 0.0)
        DecisionLedger(get_knowledge_fact_store()).recordDecision(
            tenantId=str(tenantId or "default"),
            category="phl_gate",
            scenario=str(payload.get("scenario") or "gate_chain"),
            reasoning=str(payload.get("reasoning") or "shadow would interrupt"),
            outcome=str(payload.get("outcome") or "would_interrupt"),
            confidence=min(1.0, max(0.0, confidence)),
            decisionMaker="phl_prediction",
            agentId=str(agentId or ""),
            sessionId=str(payload.get("sessionId") or ""),
            metadata={
                "mode": str(payload.get("mode") or ""),
                "gate": GATE_NAME,
            },
        )

    return _record


def predictionGateMode() -> str:
    """off|shadow|on；未设默认 shadow（只装配不拦），非法回落 off。"""
    raw = str(os.environ.get(ENV_GATES) or "shadow").strip().lower()
    return raw if raw in ("off", "shadow", "on") else "off"


def _defaultHistory(agentId: str = "", tenantId: str = "") -> List[Dict[str, Any]]:
    """当前请求用户 + agent/tenant 圈域内的工具历史；无身份回落旧行为。"""
    from neurova.core.identity_context import get_request_user_id
    from neurova.core.tool_call_journal import get_tool_call_journal

    userId = str(get_request_user_id() or "").strip()
    prefix = f"{userId}:" if userId else ""
    return get_tool_call_journal().recentEntries(
        limit=200, scopePrefix=prefix,
        agentId=str(agentId or ""), tenantId=str(tenantId or ""),
    )


class PredictionGate(StopGate):
    """工具结果预测门：最近工具历史失败概率高时提示换路，不改工具执行。"""

    name = GATE_NAME
    priority = 25

    def __init__(
        self,
        historyProvider: Optional[Callable[[], List[Mapping[str, Any]]]] = None,
        failureCeiling: float = FAILURE_CEILING,
        sideEffectPolicy: Optional[Mapping[str, Any]] = None,
        agentId: str = "",
        tenantId: str = "",
        decisionRecorder: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self._historyProvider = historyProvider or (
            lambda: _defaultHistory(agentId, tenantId)
        )
        self._failureCeiling = float(failureCeiling)
        self._sideEffectPolicy = sideEffectPolicy
        self._decisionRecorder = decisionRecorder

    def _recordDecision(
        self,
        decision: Optional[StopDecision],
        *,
        mode: str,
        scenario: str = "",
        reasoning: str = "",
        probability: Optional[float] = None,
        sessionId: str = "",
    ) -> None:
        """落 shadow/on 的决策读数；落账故障不阻断门本身。"""
        if self._decisionRecorder is None:
            return
        try:
            self._decisionRecorder({
                "mode": str(mode),
                "outcome": "interrupt" if mode == "on" else "would_interrupt",
                "scenario": str(scenario or "gate_chain"),
                "reasoning": str(
                    reasoning or (decision.reason if decision is not None else "")
                    or "shadow would interrupt"
                ),
                "confidence": float(probability or 0.0),
                "sessionId": str(sessionId or ""),
            })
        except Exception:  # noqa: BLE001 - 观测面故障不改变门决策
            logger.debug("PHL 决策落账失败（忽略）", exc_info=True)

    def _firstToolName(self, ctx: Dict[str, Any]) -> str:
        for call in ctx.get("tool_calls") or []:
            name, _params = self._parseToolCall(call)
            if name:
                return name
        return ""

    def _sideEffectPolicyRead(self) -> Mapping[str, Any]:
        """副作用策略：默认读 advanced 配置；未配置=空策略（不拦旧行为）。"""
        if self._sideEffectPolicy is not None:
            return self._sideEffectPolicy
        try:
            from neurova.core.app_settings import get_advanced_settings

            policy = get_advanced_settings().get("phl_side_effect_policy")
        except Exception:  # noqa: BLE001 - 设置故障按空策略
            return {}
        return policy if isinstance(policy, Mapping) else {}

    def _latestPrediction(self) -> Optional[Dict[str, Any]]:
        from neurova.agent.prediction_ledger import predictToolOutcome

        rows = list(self._historyProvider() or [])
        if not rows:
            return None
        latest = max(
            rows,
            key=lambda row: float(row.get("created_at") or 0.0),
        )
        toolName = str(latest.get("tool_name") or "")
        if not toolName:
            return None
        toolRows = [
            row for row in rows
            if str(row.get("tool_name") or "") == toolName
        ]
        prediction = predictToolOutcome(toolName, toolRows)
        prediction["toolName"] = toolName
        return prediction

    @staticmethod
    def _parseToolCall(call: Any) -> tuple:
        """OpenAI/Anthropic 工具调用 → (name, params)；坏参数返回空。"""
        import json

        function = call.get("function") if isinstance(call, dict) else None
        name = str((function or {}).get("name") or "")
        rawArgs = (function or {}).get("arguments") or {}
        if not name:
            return "", {}
        if isinstance(rawArgs, str):
            try:
                params = json.loads(rawArgs or "{}")
            except (TypeError, ValueError):
                return name, None
        else:
            params = rawArgs
        return name, params if isinstance(params, dict) else None

    @staticmethod
    def _missingInfoDecision(ctx: Dict[str, Any]) -> Optional[StopDecision]:
        """工具必填项缺口：确定性计数命中才拦，不猜未知工具。"""
        from neurova.agent.prediction_ledger import predictMissingInfo

        for call in ctx.get("tool_calls") or []:
            name, params = PredictionGate._parseToolCall(call)
            if not name or params is None:
                continue
            prediction = predictMissingInfo(name, params)
            if prediction.get("state") != "missing":
                continue
            missing = ", ".join(str(item) for item in prediction.get("missing") or [])
            return StopDecision(
                action=StopAction.INTERRUPT_AND_CONTINUE,
                reason="工具 %s 缺少必填参数：%s" % (name, missing),
                gate_name=GATE_NAME,
                continuation_prompt=(
                    "先补齐工具必填参数或向用户确认必要信息，不要用空参数调用。"
                ),
            )
        return None

    def _sideEffectDecision(self, ctx: Dict[str, Any]) -> Optional[StopDecision]:
        """按显式策略拦写副作用；空策略/未知工具不猜（旧行为不变）。

        策略来自 `advanced.phl_side_effect_policy`：
        `denyWriteScopes` 命中工具声明的写作用域即拦；
        `requireApprovalTools` 点名的工具一律先审批后执行。
        """
        from neurova.agent.prediction_ledger import predictSideEffect

        policy = self._sideEffectPolicyRead()
        denyScopes = {
            str(item).strip().lower()
            for item in (policy.get("denyWriteScopes") or [])
            if str(item).strip()
        }
        approvalTools = {
            str(item).strip()
            for item in (policy.get("requireApprovalTools") or [])
            if str(item).strip()
        }
        if not denyScopes and not approvalTools:
            return None
        for call in ctx.get("tool_calls") or []:
            name, params = self._parseToolCall(call)
            if not name or params is None:
                continue
            reading = predictSideEffect(name, params)
            if reading.get("state") != "write":
                continue
            if name in approvalTools:
                return StopDecision(
                    action=StopAction.INTERRUPT_AND_CONTINUE,
                    reason="工具 %s 在审批名单，先走审批再执行" % name,
                    gate_name=GATE_NAME,
                    continuation_prompt="先发起审批/向用户确认，不要直接执行写操作。",
                )
            scopes = {str(item).lower() for item in reading.get("writeScopes") or []}
            if scopes & denyScopes:
                return StopDecision(
                    action=StopAction.INTERRUPT_AND_CONTINUE,
                    reason="工具 %s 写作用域 %s 被策略禁止" % (
                        name, ",".join(sorted(scopes & denyScopes))),
                    gate_name=GATE_NAME,
                    continuation_prompt="改用只读路径，或先取得对应作用域的授权。",
                )
        return None

    def check(self, ctx: Dict[str, Any]) -> StopDecision:
        mode = predictionGateMode()
        if mode == "off":
            return StopDecision.bypass()
        sessionId = str(ctx.get("session_id") or "")
        if mode in ("on", "shadow"):
            # shadow 也真正求值：记录 on 会怎么拦，行为仍 BYPASS（A/B 观察面）。
            missing = self._missingInfoDecision(ctx)
            if missing is not None:
                self._recordDecision(
                    missing, mode=mode,
                    scenario=self._firstToolName(ctx), sessionId=sessionId)
                return missing if mode == "on" else StopDecision.bypass()
            sideEffect = self._sideEffectDecision(ctx)
            if sideEffect is not None:
                self._recordDecision(
                    sideEffect, mode=mode,
                    scenario=self._firstToolName(ctx), sessionId=sessionId)
                return sideEffect if mode == "on" else StopDecision.bypass()
        prediction = self._latestPrediction()
        if prediction is None:
            return StopDecision.bypass()
        probability = prediction.get("successProbability")
        if (
            prediction.get("confidence") != "measured"
            or probability is None
            or float(probability) > self._failureCeiling
        ):
            return StopDecision.bypass()
        toolName = str(prediction.get("toolName") or "")
        if mode == "shadow":
            self._recordDecision(
                None, mode="shadow", scenario=toolName,
                reasoning=(
                    "工具 %s 历史成功率预测仅 %.2f（样本 %s），shadow 建议换路"
                    % (toolName, float(probability),
                       int(prediction.get("sampleCount") or 0))
                ),
                probability=float(probability), sessionId=sessionId,
            )
            return StopDecision.bypass()
        decision = StopDecision(
            action=StopAction.INTERRUPT_AND_CONTINUE,
            reason=(
                "工具 %s 历史成功率预测仅 %.2f（样本 %s），高失败概率，"
                "建议换路或先澄清" % (
                    toolName, float(probability),
                    int(prediction.get("sampleCount") or 0),
                )
            ),
            gate_name=self.name,
            continuation_prompt=(
                "上一工具的历史成功率很低；不要原样重试。先说明失败可能原因，"
                "改用替代路径或向用户确认必要信息。"
            ),
        )
        self._recordDecision(
            decision, mode="on", scenario=toolName,
            probability=float(probability), sessionId=sessionId)
        return decision


def buildPredictionGate(
    agentId: str = "", tenantId: str = ""
) -> Optional[PredictionGate]:
    """装配入口：off 返回 None；shadow/on 返回门实例（默认 shadow）。

    `NEUROVA_PHL_DECISION_LEDGER=on` 时附决策落账（写既有 ontology_decisions），
    默认关——观测开关不影响门行为。
    """
    if predictionGateMode() == "off":
        return None
    recorder = (
        _decisionLedgerRecorder(agentId, tenantId)
        if decisionLedgerEnabled() else None
    )
    return PredictionGate(
        agentId=agentId, tenantId=tenantId, decisionRecorder=recorder)


__all__ = [
    "ENV_DECISION_LEDGER",
    "ENV_GATES",
    "FAILURE_CEILING",
    "PredictionGate",
    "buildPredictionGate",
    "decisionLedgerEnabled",
    "predictionGateMode",
]
