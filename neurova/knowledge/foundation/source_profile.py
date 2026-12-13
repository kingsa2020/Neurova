# -*- coding: utf-8 -*-
"""O4：源条件化冲突裁决的显式源画像。

只回答“有明确信任差时如何选”，不把“某个源一定对”写死：
- 所有成员都必须带 SourceProfile，否则不自动裁决；
- 最高信任与次高信任差小于 `MIN_TRUST_MARGIN` → 留人工；
- 返回 policy/winner/basis，由 `KnowledgeConflictJudge.decide` 消费。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence

#: 自动裁决所需的最小信任差；小于此值视为近平局。
MIN_TRUST_MARGIN = 0.05


@dataclass(frozen=True)
class SourceProfile:
    """事实来源画像（只用于裁决，不替代事实本身）。"""

    sourceType: str = ""
    trust: float = 0.5
    latency: float = 0.0
    granularity: str = ""


def selectSourcePolicy(
    memberIds: Sequence[str],
    profiles: Optional[Mapping[str, SourceProfile]],
) -> Optional[Dict[str, Any]]:
    """按显式源信任选 winner；缺画像/近平局返回 manual（winner=None）。"""
    if not profiles or not memberIds:
        return None
    entries = []
    for factId in memberIds:
        profile = profiles.get(str(factId))
        if profile is None:
            return None
        entries.append((str(factId), profile))
    if len(entries) < 2:
        return None
    ordered = sorted(entries, key=lambda pair: (-float(pair[1].trust), pair[0]))
    winnerId, winner = ordered[0]
    runnerUpId, runnerUp = ordered[1]
    margin = float(winner.trust) - float(runnerUp.trust)
    if margin < MIN_TRUST_MARGIN:
        return {
            "policy": "manual",
            "winner": None,
            "basis": (
                "源信任差不足（%.2f vs %.2f，margin %.2f < %.2f），留人工"
                % (winner.trust, runnerUp.trust, margin, MIN_TRUST_MARGIN)
            ),
        }
    return {
        "policy": "source_trust",
        "winner": winnerId,
        "basis": (
            "按源画像信任裁决：%s(%s, trust=%.2f) 高于 %s(%s, trust=%.2f)，margin=%.2f"
            % (
                winnerId, winner.sourceType or "unknown", winner.trust,
                runnerUpId, runnerUp.sourceType or "unknown", runnerUp.trust,
                margin,
            )
        ),
    }
