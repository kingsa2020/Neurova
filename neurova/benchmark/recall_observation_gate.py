# -*- coding: utf-8 -*-
"""M1 观察期门禁：3 批 / ≥14 天 + A/B 指标不退化。

只做门禁判定，不自动翻默认、不退役。`simulated` 记录会被如实计数并标注——
开发环境可用回溯日期填充 fixture，但模拟记录本身阻断 `eligible`，
不得当成生产观察期。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Mapping, Sequence

MIN_BATCHES = 3
MIN_OBSERVED_DAYS = 14
MIN_MRR = 0.65
MIN_HIT5 = 0.75


def _instant(value: Any) -> datetime:
    text = str(value or "").strip()
    if not text:
        return datetime.min
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min
    return parsed.replace(tzinfo=None)


def evaluateObservationGate(
    records: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """按批次数、时间跨度与指标下限判定观察期是否达标。"""
    rows: List[Mapping[str, Any]] = list(records or [])
    if not rows:
        return {
            "eligible": False, "batches": 0, "observedDays": 0,
            "simulatedCount": 0, "simulated": False,
            "basis": "无观察记录",
        }
    instants = [_instant(row.get("observedAt")) for row in rows]
    valid = [stamp for stamp in instants if stamp != datetime.min]
    observedDays = (
        (max(valid) - min(valid)).days if valid else 0
    )
    batches = len(rows)
    simulatedCount = sum(1 for row in rows if row.get("simulated"))
    mrr = min(float(row.get("mrr") or 0.0) for row in rows)
    hit5 = min(float(row.get("hit5") or 0.0) for row in rows)
    trap = max(int(row.get("trapDelta") or 0) for row in rows)
    reasons: List[str] = []
    if simulatedCount:
        reasons.append(
            "含 %s 条 simulated 记录（模拟不构成真实观察期）" % simulatedCount
        )
    if batches < MIN_BATCHES:
        reasons.append("批次数 %s < %s" % (batches, MIN_BATCHES))
    if observedDays < MIN_OBSERVED_DAYS:
        reasons.append("观察期 %s 天 < %s 天" % (observedDays, MIN_OBSERVED_DAYS))
    if mrr < MIN_MRR:
        reasons.append("MRR %s < %s" % (mrr, MIN_MRR))
    if hit5 < MIN_HIT5:
        reasons.append("hit5 %s < %s" % (hit5, MIN_HIT5))
    if trap > 0:
        reasons.append("decoy trap 恶化 +%s" % trap)
    return {
        "eligible": not reasons,
        "batches": batches,
        "observedDays": observedDays,
        "simulatedCount": simulatedCount,
        "simulated": simulatedCount > 0,
        "minMrr": round(mrr, 4),
        "minHit5": round(hit5, 4),
        "maxTrapDelta": trap,
        "basis": "通过" if not reasons else "；".join(reasons),
    }
