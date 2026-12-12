# -*- coding: utf-8 -*-
"""P5-1 信号分级契约（立案前的严重度判定单源）。

仓库当前没有独立 SignalBus 实现；RSI 迭代的 ``feedback_signals`` 是现成
信号源。本模块把“哪条信号够格升级为人工提案”的阈值口径收敛到一处：
- measurement_blind：度量失明即高严重度（"量不出来"不能读成"没问题"）；
- 性能读数 < 0.5：高严重度；
- 无性能读数：不判（不凭空提案）；
- 其余：正常。

纯函数，供 ``_escalate_to_proposer_if_needed`` 与后续立案器共用。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

__all__ = ["PERFORMANCE_KEYS", "SEVERITY_HIGH", "classifySignal", "extractPerformance"]

SEVERITY_HIGH = "high"
SEVERITY_NONE = "none"

#: 性能字段优先级（与历史 _extract_performance 逐字一致）。
PERFORMANCE_KEYS = ("performance_score", "success_rate", "avg_success_rate", "stability")

#: 性能升级线：低于该值才立案（沿用既有口径，避免行为漂移）。
ESCALATION_PERFORMANCE_FLOOR = 0.5


def extractPerformance(signals: Dict[str, Any]) -> Optional[float]:
    """按优先级取首个 0..1 数值性能读数；无则 None（不臆造）。"""
    if not isinstance(signals, dict):
        return None
    for key in PERFORMANCE_KEYS:
        value = signals.get(key)
        if isinstance(value, (int, float)) and 0.0 <= value <= 1.0:
            return float(value)
    return None


def classifySignal(
    signals: Dict[str, Any], *, measurementBlind: bool = False
) -> Dict[str, Any]:
    """信号严重度分类（纯函数，返回 severity/performance/reason）。

    reason 取值：``measurement_blind`` / ``no_performance_reading`` /
    ``low_performance`` / ``above_threshold`` / ``not_a_mapping``。
    """
    if not isinstance(signals, dict):
        return {
            "severity": SEVERITY_NONE,
            "performance": None,
            "reason": "not_a_mapping",
        }
    performance = extractPerformance(signals)
    if performance is None:
        # 历史口径优先：没有性能读数就不立案（即便收敛态是 measurement_blind）。
        return {
            "severity": SEVERITY_NONE,
            "performance": None,
            "reason": "no_performance_reading",
        }
    if measurementBlind:
        return {
            "severity": SEVERITY_HIGH,
            "performance": performance,
            "reason": "measurement_blind",
        }
    if performance < ESCALATION_PERFORMANCE_FLOOR:
        return {
            "severity": SEVERITY_HIGH,
            "performance": performance,
            "reason": "low_performance",
        }
    return {
        "severity": SEVERITY_NONE,
        "performance": performance,
        "reason": "above_threshold",
    }
