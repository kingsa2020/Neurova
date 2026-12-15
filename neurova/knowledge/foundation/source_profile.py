# -*- coding: utf-8 -*-
"""O4：源条件化冲突裁决的显式源画像。

只回答“有明确信任差时如何选”，不把“某个源一定对”写死：
- 所有成员都必须带 SourceProfile，否则不自动裁决；
- 最高信任与次高信任差小于 `MIN_TRUST_MARGIN` → 留人工；
- 返回 policy/winner/basis，由 `KnowledgeConflictJudge.decide` 消费。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence

#: 自动裁决所需的最小信任差；小于此值视为近平局。
MIN_TRUST_MARGIN = 0.05

#: 自动估 trust 所需的最小同源采纳样本数；不足不自动裁。
MIN_AUTO_TRUST_SAMPLES = 5


@dataclass(frozen=True)
class SourceProfile:
    """事实来源画像（只用于裁决，不替代事实本身）。"""

    sourceType: str = ""
    trust: float = 0.5
    latency: float = 0.0
    granularity: str = ""


def trustFromOutcomes(
    outcomes: Sequence[str], *, minSamples: int = MIN_AUTO_TRUST_SAMPLES
) -> Optional[Dict[str, Any]]:
    """同源 success/failure 历史 → trust；样本不足返回 None（不猜）。"""
    success = sum(1 for outcome in outcomes if str(outcome) == "success")
    failure = sum(1 for outcome in outcomes if str(outcome) == "failure")
    total = success + failure
    if total < int(minSamples):
        return None
    return {"trust": round(success / total, 4), "sampleCount": total}


def inferTrustBySource(
    store: Any, *, agentId: str = "default", tenantId: str = "default"
) -> Dict[str, Dict[str, Any]]:
    """从事实 qualifier 的 `_source_profile.sourceType` + adoption_outcome 估 trust。"""
    rows = store.queryReadOnly(
        "SELECT qualifier_json, adoption_outcome FROM knowledge_facts"
        " WHERE agent_id = ? AND tenant_id = ?"
        " AND adoption_outcome IN ('success', 'failure')",
        (agentId, tenantId),
    )
    outcomes: Dict[str, list] = {}
    for row in rows:
        raw = row.get("qualifier_json")
        try:
            qualifier = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            continue
        profile = qualifier.get("_source_profile") or {}
        sourceType = str(profile.get("sourceType") or "")
        if not sourceType:
            continue
        outcomes.setdefault(sourceType, []).append(str(row["adoption_outcome"]))
    inferred: Dict[str, Dict[str, Any]] = {}
    for sourceType, values in outcomes.items():
        stats = trustFromOutcomes(values)
        if stats is not None:
            inferred[sourceType] = stats
    return inferred


#: 粒度由粗到细的**显式闭集**；未登记字符串不参与自动裁决（不猜）。
GRANULARITY_RANK = {
    "batch": 1, "daily": 2, "hourly": 3, "event": 4, "realtime": 5,
}


def selectSourcePolicy(
    memberIds: Sequence[str],
    profiles: Optional[Mapping[str, SourceProfile]],
    *,
    conflictKind: str = "",
) -> Optional[Dict[str, Any]]:
    """按显式源信任选 winner；近平局按冲突类型看 latency/granularity。

    - 信任差 ≥ MIN_TRUST_MARGIN：source_trust；
    - `temporal` 近平局：唯一最低 latency 胜（更接近事件时刻）；
    - `value` 近平局：粒度闭集内唯一最细者胜（realtime > event > hourly > daily > batch）；
    - 其余/不唯一/无字段：manual，不猜。
    """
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
        if str(conflictKind or "").lower() == "temporal":
            latencies = [(factId, float(profile.latency))
                         for factId, profile in entries]
            bestLatency = min(value for _, value in latencies)
            fastest = [factId for factId, value in latencies
                       if value == bestLatency]
            if bestLatency > 0 and len(fastest) == 1:
                return {
                    "policy": "source_latency",
                    "winner": fastest[0],
                    "basis": (
                        "temporal 近平局按最低 latency：%s=%.3f（其余 %s）"
                        % (fastest[0], bestLatency,
                           ", ".join("%s=%s" % item for item in latencies))
                    ),
                }
        if str(conflictKind or "").lower() == "value":
            ranked = [(factId, GRANULARITY_RANK.get(
                str(profile.granularity or "").strip().lower(), 0))
                for factId, profile in entries]
            bestRank = max(rank for _, rank in ranked)
            finest = [factId for factId, rank in ranked if rank == bestRank]
            if bestRank > 0 and len(finest) == 1:
                return {
                    "policy": "source_granularity",
                    "winner": finest[0],
                    "basis": (
                        "value 近平局按最细粒度：%s=%s（闭集 %s）"
                        % (finest[0],
                           next(profile.granularity for factId, profile in entries
                                if factId == finest[0]),
                           "/".join(sorted(GRANULARITY_RANK,
                                           key=GRANULARITY_RANK.get)))
                    ),
                }
        return {
            "policy": "manual",
            "winner": None,
            "basis": (
                "源信任差不足（%.2f vs %.2f，margin %.2f < %.2f），"
                "conflictKind=%s 无可判定 latency/granularity 优势，留人工"
                % (winner.trust, runnerUp.trust, margin, MIN_TRUST_MARGIN,
                   conflictKind or "unspecified")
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
