# -*- coding: utf-8 -*-
"""P6-1 第一片：金丝雀窗长调参**提议**（只提议，不应用）。

证据：最近 N 个终局世代的回滚率。窗口样本不足 → unevidenced；有回滚 →
窗长翻倍（区间内），无回滚 → 减半（区间内）。真正的入账仍走
EvolutionPolicy 版本账（下一片接 `apply`），本模块不写任何状态。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from neurova.evolution.rsi import policy as policyModule

__all__ = ["MIN_TUNING_SAMPLES", "proposeCanaryWindowTuning"]

MIN_TUNING_SAMPLES = 20
_TERMINAL = ("deployed", "rejected", "rolled_back")


def proposeCanaryWindowTuning(
    policy: Any, generations: Iterable[Any], *, minSamples: int = MIN_TUNING_SAMPLES
) -> Dict[str, Any]:
    """按回滚率提议 canaryWindow（step=×2/÷2，钳制在 policy 允许区间）。"""
    current = getattr(policy, "canaryWindow", None) if policy is not None else None
    if current is None:
        return {
            "state": "unevidenced",
            "field": "canaryWindow",
            "current": None,
            "proposed": None,
            "reason": "当前 canaryWindow=None（治理默认），无调参基准",
            "samples": 0,
        }
    recent: List[Any] = []
    for gen in generations or []:
        if str(getattr(gen, "status", "")) in _TERMINAL:
            recent.append(gen)
    recent = recent[-max(1, int(minSamples)):]
    if len(recent) < int(minSamples):
        return {
            "state": "unevidenced",
            "field": "canaryWindow",
            "current": int(current),
            "proposed": None,
            "reason": f"终局世代 {len(recent)} < {minSamples}，样本不足不调",
            "samples": len(recent),
        }
    rolledBack = sum(
        1 for gen in recent if str(getattr(gen, "status", "")) == "rolled_back"
    )
    if rolledBack > 0:
        proposed = min(int(current) * 2, policyModule.MAX_CANARY_WINDOW_SECONDS)
        reason = f"近 {len(recent)} 代回滚 {rolledBack} 次，窗长翻倍观察"
    else:
        proposed = max(int(current) // 2, policyModule.MIN_CANARY_WINDOW_SECONDS)
        reason = f"近 {len(recent)} 代零回滚，窗长减半提速"
    if proposed == int(current):
        return {
            "state": "no_change",
            "field": "canaryWindow",
            "current": int(current),
            "proposed": int(current),
            "reason": reason + "（已到区间边界）",
            "samples": len(recent),
        }
    return {
        "state": "proposed",
        "field": "canaryWindow",
        "current": int(current),
        "proposed": int(proposed),
        "reason": reason,
        "samples": len(recent),
        "rolled_back": rolledBack,
    }
