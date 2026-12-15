# -*- coding: utf-8 -*-
"""M1 质量契约：把各检索源的证据统一折算成 `QualityReading`。

八生产方此前各持一套公式（数量/相关度/路由/跳数/常量），同一批候选在不同
源上不可比。本模块只做一件事：把证据形状固定成 `{hits, relevance, base,
hops, constant}` 并给出 `score + state + basis`。`unevidenced` 表示没有读数，
不是 0 分，也不得折算成低分。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional

#: 证据状态闭集；与 CQ accuracy_state、adoption outcome 一样，三态不互相折算。
QUALITY_STATES = ("measured", "unevidenced")


@dataclass(frozen=True)
class QualityReading:
    """一次质量读数：分数仍是 float，三态走独立 state，basis 留证据。"""

    score: float
    state: str = "measured"
    basis: Dict[str, Any] = field(default_factory=dict)


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def qualityFromEvidence(
    *,
    source: str,
    hits: int = 0,
    countScale: int = 10,
    relevance: float = 0.0,
    base: float = 0.0,
    weights: Optional[Mapping[str, float]] = None,
    constant: Optional[float] = None,
    mode: str = "auto",
    relevanceFloor: float = 0.0,
    hops: Optional[int] = None,
    minHops: int = 2,
    hopBase: float = 0.85,
    hopPenalty: float = 0.15,
    minScore: float = 0.0,
    evidenceState: str = "",
) -> QualityReading:
    """统一证据读数。

    - `weighted`：count(hits/countScale) 与 relevance 按 weights 加权；
    - `constant`：缓存/降级等常数档；
    - `hops`：图检索按最短跳数递减；
    - `relevanceFloor`：知识检索“命中数加权”与“词面重合”两通道取大。

    `hits<=0` 或显式 `evidenceState="unevidenced"` 时 state 为 unevidenced；
    score 仍可保留 0.0，但调用方不得把它当“低分”淘汰（见 `should_need_more_context`）。
    """
    hitCount = max(0, int(hits))
    relevanceValue = _clamp(relevance)
    baseValue = _clamp(base)
    countScore = _clamp(hitCount / max(1, int(countScale)))
    if mode == "auto":
        mode = "constant" if constant is not None else (
            "hops" if hops is not None else "weighted")

    if mode == "constant":
        score = _clamp(constant if constant is not None else 0.0)
    elif mode == "hops":
        hopValue = int(hops if hops is not None else minHops)
        score = _clamp(
            hopBase - hopPenalty * max(hopValue - int(minHops), 0),
            low=minScore,
        )
    elif mode == "weighted":
        weightMap = dict(weights or {"count": 0.6, "relevance": 0.4})
        score = (
            float(weightMap.get("count", 0.0)) * countScore
            + float(weightMap.get("relevance", 0.0)) * relevanceValue
            + float(weightMap.get("base", 0.0)) * baseValue
        )
        if relevanceFloor:
            score = max(score, float(relevanceFloor) * relevanceValue)
        score = _clamp(score)
    else:
        raise ValueError("未知质量模式: %r" % mode)

    state = "unevidenced" if (
        hitCount <= 0 or str(evidenceState or "").strip().lower() == "unevidenced"
    ) else "measured"
    basis: Dict[str, Any] = {
        "source": str(source or ""),
        "mode": mode,
        "hits": hitCount,
        "countScore": round(countScore, 4),
        "relevance": round(relevanceValue, 4),
    }
    if mode == "weighted":
        basis["base"] = round(baseValue, 4)
        basis["weights"] = dict(weights or {"count": 0.6, "relevance": 0.4})
        if relevanceFloor:
            basis["relevanceFloor"] = float(relevanceFloor)
    elif mode == "constant":
        basis["constant"] = round(float(constant if constant is not None else 0.0), 4)
    elif mode == "hops":
        basis["hops"] = int(hops if hops is not None else minHops)
        basis["minHops"] = int(minHops)
        basis["hopBase"] = float(hopBase)
        basis["hopPenalty"] = float(hopPenalty)
    if evidenceState:
        basis["evidenceState"] = str(evidenceState)
    return QualityReading(score=score, state=state, basis=basis)
