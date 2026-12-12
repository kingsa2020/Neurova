# -*- coding: utf-8 -*-
"""P6-1 第一片：金丝雀窗长调参**提议**（只提议，不应用）。

证据：最近 N 个终局世代的回滚率。窗口样本不足 → unevidenced；有回滚 →
窗长翻倍（区间内），无回滚 → 减半（区间内）。真正的入账仍走
EvolutionPolicy 版本账（下一片接 `apply`），本模块不写任何状态。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from neurova.evolution.rsi import policy as policyModule

__all__ = [
    "MIN_TUNING_SAMPLES",
    "proposeBudgetTuning",
    "proposeCanaryWindowTuning",
    "proposeShadowConcurrencyTuning",
]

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


def _budgetProposal(
    field: str,
    current: int,
    values: List[int],
    minimum: int,
    maximum: int,
    *,
    samples: int,
    minSamples: int,
) -> Dict[str, Any]:
    if samples < int(minSamples):
        return {
            "state": "unevidenced",
            "field": field,
            "current": int(current),
            "proposed": None,
            "reason": f"带遥测世代 {samples} < {minSamples}，样本不足不调",
            "samples": samples,
        }
    over = [value for value in values if value > int(current)]
    if not over:
        return {
            "state": "no_change",
            "field": field,
            "current": int(current),
            "proposed": int(current),
            "reason": "近样本无超限世代，预算不下调也不上调（保守）",
            "samples": samples,
        }
    proposed = min(max(int(current) * 2, minimum), maximum)
    return {
        "state": "proposed",
        "field": field,
        "current": int(current),
        "proposed": int(proposed),
        "reason": f"{len(over)}/{samples} 个世代超当前预算，上限翻倍观察",
        "samples": samples,
        "over_budget": len(over),
    }


def proposeBudgetTuning(
    policy: Any,
    generations: Iterable[Any],
    *,
    minSamples: int = MIN_TUNING_SAMPLES,
) -> List[Dict[str, Any]]:
    """按每代遥测提议 maxTokens/maxWall（只提议，不应用）。

    只有“有世代超限”才提议翻倍；从不自动下调（截断风险不对称）。无策略/
    无遥测 → unevidenced。
    """
    if policy is None:
        return [
            {
                "state": "unevidenced",
                "field": field,
                "current": None,
                "proposed": None,
                "reason": "无策略版本",
                "samples": 0,
            }
            for field in ("maxTokensPerGeneration", "maxWallMs")
        ]
    tokenValues: List[int] = []
    wallValues: List[int] = []
    for gen in generations or []:
        telemetry = getattr(gen, "telemetry", None) or {}
        if not isinstance(telemetry, dict):
            continue
        token = telemetry.get("tokenDelta")
        wall = telemetry.get("wallMs")
        if isinstance(token, (int, float)) and token >= 0:
            tokenValues.append(int(token))
        if isinstance(wall, (int, float)) and wall >= 0:
            wallValues.append(int(wall))
    tokenValues = tokenValues[-int(minSamples):]
    wallValues = wallValues[-int(minSamples):]
    return [
        _budgetProposal(
            "maxTokensPerGeneration",
            int(policy.maxTokensPerGeneration),
            tokenValues,
            policyModule.MIN_MAX_TOKENS_PER_GENERATION,
            policyModule.MAX_MAX_TOKENS_PER_GENERATION,
            samples=len(tokenValues),
            minSamples=minSamples,
        ),
        _budgetProposal(
            "maxWallMs",
            int(policy.maxWallMs),
            wallValues,
            policyModule.MIN_MAX_WALL_MS,
            policyModule.MAX_MAX_WALL_MS,
            samples=len(wallValues),
            minSamples=minSamples,
        ),
    ]


def proposeShadowConcurrencyTuning(
    policy: Any,
    generations: Iterable[Any],
    *,
    minSamples: int = MIN_TUNING_SAMPLES,
) -> Dict[str, Any]:
    """按影子排队/超时证据提议 shadowConcurrency（只提议，不自动降）。"""
    if policy is None:
        return {
            "state": "unevidenced",
            "field": "shadowConcurrency",
            "current": None,
            "proposed": None,
            "reason": "无策略版本",
            "samples": 0,
        }
    current = int(getattr(policy, "shadowConcurrency", 1))
    queued = 0
    timeouts = 0
    failures = 0
    samples = 0
    for gen in generations or []:
        telemetry = getattr(gen, "telemetry", None) or {}
        if not isinstance(telemetry, dict):
            continue
        if "shadowQueueDepthPeak" not in telemetry:
            continue
        samples += 1
        queued += max(0, int(telemetry.get("shadowQueueDepthPeak") or 0))
        timeouts += max(0, int(telemetry.get("shadowTimeoutCount") or 0))
        failures += max(0, int(telemetry.get("shadowFailureCount") or 0))
    if samples < int(minSamples):
        return {
            "state": "unevidenced",
            "field": "shadowConcurrency",
            "current": current,
            "proposed": None,
            "reason": f"带影子遥测世代 {samples} < {minSamples}，样本不足不调",
            "samples": samples,
        }
    if (timeouts or queued) and current < policyModule.MAX_SHADOW_CONCURRENCY:
        proposed = min(current + 1, policyModule.MAX_SHADOW_CONCURRENCY)
        return {
            "state": "proposed",
            "field": "shadowConcurrency",
            "current": current,
            "proposed": proposed,
            "reason": (
                f"近 {samples} 代排队峰值累计 {queued}、超时 {timeouts}，并发 +1 观察"
            ),
            "samples": samples,
            "queued": queued,
            "timeouts": timeouts,
        }
    return {
        "state": "no_change",
        "field": "shadowConcurrency",
        "current": current,
        "proposed": current,
        "reason": "近样本无排队/超时（或已到上限），不自动下调",
        "samples": samples,
        "queued": queued,
        "timeouts": timeouts,
        "failures": failures,
    }
