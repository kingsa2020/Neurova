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

ENV_GATES = "NEUROVA_PHL_GATES"
FAILURE_CEILING = 0.35
GATE_NAME = "phl_prediction"


def predictionGateMode() -> str:
    """off|shadow|on；未设默认 shadow（只装配不拦），非法回落 off。"""
    raw = str(os.environ.get(ENV_GATES) or "shadow").strip().lower()
    return raw if raw in ("off", "shadow", "on") else "off"


def _defaultHistory() -> List[Dict[str, Any]]:
    """当前请求用户作用域内的工具历史；无身份时回落全库（旧行为）。"""
    from neurova.core.identity_context import get_request_user_id
    from neurova.core.tool_call_journal import get_tool_call_journal

    userId = str(get_request_user_id() or "").strip()
    prefix = f"{userId}:" if userId else ""
    return get_tool_call_journal().recentEntries(limit=200, scopePrefix=prefix)


class PredictionGate(StopGate):
    """工具结果预测门：最近工具历史失败概率高时提示换路，不改工具执行。"""

    name = GATE_NAME
    priority = 25

    def __init__(
        self,
        historyProvider: Optional[Callable[[], List[Mapping[str, Any]]]] = None,
        failureCeiling: float = FAILURE_CEILING,
    ):
        self._historyProvider = historyProvider or _defaultHistory
        self._failureCeiling = float(failureCeiling)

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
    def _missingInfoDecision(ctx: Dict[str, Any]) -> Optional[StopDecision]:
        """工具必填项缺口：确定性计数命中才拦，不猜未知工具。"""
        import json

        from neurova.agent.prediction_ledger import predictMissingInfo

        for call in ctx.get("tool_calls") or []:
            function = call.get("function") if isinstance(call, dict) else None
            name = str((function or {}).get("name") or "")
            rawArgs = (function or {}).get("arguments") or {}
            if not name:
                continue
            if isinstance(rawArgs, str):
                try:
                    params = json.loads(rawArgs or "{}")
                except (TypeError, ValueError):
                    continue
            else:
                params = rawArgs
            if not isinstance(params, dict):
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

    def check(self, ctx: Dict[str, Any]) -> StopDecision:
        if predictionGateMode() == "off":
            return StopDecision.bypass()
        if predictionGateMode() == "on":
            missing = self._missingInfoDecision(ctx)
            if missing is not None:
                return missing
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
        if predictionGateMode() == "shadow":
            return StopDecision.bypass()
        toolName = str(prediction.get("toolName") or "")
        return StopDecision(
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


def buildPredictionGate() -> Optional[PredictionGate]:
    """装配入口：off 返回 None；shadow/on 返回门实例（默认 shadow）。"""
    if predictionGateMode() == "off":
        return None
    return PredictionGate()


__all__ = [
    "ENV_GATES",
    "FAILURE_CEILING",
    "PredictionGate",
    "buildPredictionGate",
    "predictionGateMode",
]
