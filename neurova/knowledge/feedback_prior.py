"""采纳反馈的检索重排先验（单一权重表 + 组合权威度信号）。

UO-6：在既有采纳三态权重之上叠加**有界**权威度信号：
`evidence_state` / `confidence` / `source_profile` / 采纳三态。
纪律：
- 证据门优先：非 `evidenced` 证据态不给正加成（`unevidenced` 封顶 1.0、
  `failed` 封顶 0.75）；`confidence` 仅在 `evidenced` 时计入；
  `injected_count` 只作统计读数，不参与排序（热度不是质量）；
- 所有因子都是小范围乘数，权重只在本文件一处定义；旧字段
  `base_score` / `adoption_prior` / `adoption_outcome` 保持兼容；
- 排序结果带 per-result `rank` / `rank_reason` / `authority_prior`，
  调用方可向用户/模型解释「为什么排这个序」。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

#: 唯一采纳权重表；新增三态必须在这里登记，不在调用点各写一份。
ADOPTION_WEIGHTS: Dict[str, float] = {
    "success": 1.10,
    "unevidenced": 1.0,
    "failure": 0.60,
}
ADOPTION_NEUTRAL = 1.0

#: 权威度因子（单源、有界）。evidence_state 缺省（文档条目）按中性 1.0。
AUTHORITY_EVIDENCE_WEIGHTS: Dict[str, float] = {
    "evidenced": 1.05,
    "unevidenced": 0.95,
    "failed": 0.70,
}
AUTHORITY_EVIDENCE_DEFAULT = 1.0
#: 非 evidenced 的权威度上限（证据不压过纪律：采纳/置信不能把无据项抬过中性）。
AUTHORITY_EVIDENCE_CAPS: Dict[str, float] = {
    "unevidenced": 1.0,
    "failed": 0.75,
}
AUTHORITY_CONFIDENCE_BASE = 0.95
AUTHORITY_CONFIDENCE_SPAN = 0.10
AUTHORITY_TRUST_BASE = 0.95
AUTHORITY_TRUST_SPAN = 0.10
AUTHORITY_PRIOR_MIN = 0.50
AUTHORITY_PRIOR_MAX = 1.15

#: 冲突裁决最后一级信号所需的最小权威度差（与源信任 MIN_TRUST_MARGIN 同量级）。
AUTHORITY_CONFLICT_MARGIN = 0.05


def adoptionWeight(outcome: Any) -> float:
    return ADOPTION_WEIGHTS.get(str(outcome or "").strip().lower(), ADOPTION_NEUTRAL)


def _safeInt(value: Any, default: int = 0) -> int:
    """安全整数读数：非法值回落默认（只用于统计展示，不影响排序）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _optUnit(value: Any) -> Optional[float]:
    """可选 [0,1] 数值：None/非法返回 None（不猜），数值钳位到 [0,1]。"""
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, parsed))


def _sourceTrustOf(item: Dict[str, Any], sourceTrust: Any = None) -> Optional[float]:
    """源信任取值：显式覆盖 > item.source_profile.trust > qualifier._source_profile.trust。"""
    if sourceTrust is not None:
        return _optUnit(sourceTrust)
    profile = item.get("source_profile")
    if not isinstance(profile, dict):
        qualifier = item.get("qualifier")
        profile = (qualifier.get("_source_profile")
                   if isinstance(qualifier, dict) else None)
    if not isinstance(profile, dict):
        return None
    return _optUnit(profile.get("trust"))


def authoritySignal(item: Dict[str, Any], *, sourceTrust: Any = None) -> Dict[str, Any]:
    """组合权威度信号：返回 prior（有界乘数）+ components + 可读 reasons。

    组合公式（全部因子单源）：
      prior = adoptionWeight × evidenceWeight × confidenceWeight × trustWeight
    证据门：evidence_state 为 unevidenced/failed 时先按对应上限封顶；
    confidence 只在 evidenced 时计入；source_profile trust 任意态可读但受上限约束。
    """
    item = item if isinstance(item, dict) else {}
    state = str(item.get("evidence_state") or "").strip().lower()
    evidenceWeight = AUTHORITY_EVIDENCE_WEIGHTS.get(state, AUTHORITY_EVIDENCE_DEFAULT)

    confidenceVal = _optUnit(item.get("confidence"))
    confidenceWeight = 1.0
    if state == "evidenced" and confidenceVal is not None:
        confidenceWeight = round(
            AUTHORITY_CONFIDENCE_BASE + AUTHORITY_CONFIDENCE_SPAN * confidenceVal, 4)

    trustVal = _sourceTrustOf(item, sourceTrust)
    trustWeight = 1.0
    if trustVal is not None:
        trustWeight = round(
            AUTHORITY_TRUST_BASE + AUTHORITY_TRUST_SPAN * trustVal, 4)

    outcomeRaw = item.get("latest_adoption_outcome") or item.get("adoption_outcome")
    outcome = str(outcomeRaw or "").strip().lower()
    adoptionW = adoptionWeight(outcome)

    prior = adoptionW * evidenceWeight * confidenceWeight * trustWeight
    cap = AUTHORITY_EVIDENCE_CAPS.get(state)
    if cap is not None:
        prior = min(prior, cap)
    prior = round(max(AUTHORITY_PRIOR_MIN, min(AUTHORITY_PRIOR_MAX, prior)), 4)

    reasons: List[str] = []
    if outcome or adoptionW != ADOPTION_NEUTRAL:
        reasons.append("adoption=%s(%.2f)" % (outcome or "unset", adoptionW))
    if state:
        reasons.append("evidence=%s(%.2f)" % (state, evidenceWeight))
    if confidenceWeight != 1.0:
        reasons.append("confidence=%.2f(%.2f)" % (confidenceVal, confidenceWeight))
    if trustWeight != 1.0:
        reasons.append("source_trust=%.2f(%.2f)" % (trustVal, trustWeight))
    if not reasons:
        reasons.append("neutral")

    components = {
        "evidence_state": state or None,
        "evidence_weight": evidenceWeight,
        "confidence": confidenceVal,
        "confidence_weight": confidenceWeight,
        "source_trust": trustVal,
        "source_weight": trustWeight,
        "adoption_outcome": outcome or None,
        "adoption_weight": adoptionW,
        "injected_count": _safeInt(item.get("injected_count")),
    }
    return {"prior": prior, "components": components, "reasons": reasons}


def authorityPrior(item: Dict[str, Any], *, sourceTrust: Any = None) -> float:
    """组合权威度乘数（authoritySignal(item)['prior'] 的轻量入口）。"""
    return authoritySignal(item, sourceTrust=sourceTrust)["prior"]


def outcomeFromFeedback(feedback: Any = None, correctedAnswer: Any = "",
                        explicitOutcome: Any = None) -> Optional[str]:
    """反馈载荷 → 采纳三态的单一口径（like→success / dislike→failure /
    有 corrected_answer→failure；显式 outcome 优先；全空返回 None）。"""
    if explicitOutcome is not None and str(explicitOutcome).strip():
        value = str(explicitOutcome).strip().lower()
        if value not in ADOPTION_WEIGHTS:
            raise ValueError("未知 adoption_outcome: %r（有效值: %s）"
                             % (explicitOutcome, " / ".join(ADOPTION_WEIGHTS)))
        return value
    if str(correctedAnswer or "").strip():
        return "failure"
    label = str(feedback or "").strip().lower()
    if label == "like":
        return "success"
    if label == "dislike":
        return "failure"
    return None


def rerankByAdoption(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 RRF 分 × 组合权威度乘数重排；保留 base_score/adoption_prior 供审计。

    每行输出：base_score、adoption_prior、authority_prior、authority（完整信号）、
    rank（1 起）、rank_reason（可直接展示的因子串）、score。
    """
    ranked: List[Dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        base = float(item.get("score", 0.0) or 0.0)
        adoption = adoptionWeight(
            item.get("latest_adoption_outcome") or item.get("adoption_outcome"))
        signal = authoritySignal(item)
        prior = signal["prior"]
        row = dict(item)
        row["base_score"] = base
        row["adoption_prior"] = adoption
        row["authority_prior"] = prior
        row["authority"] = signal
        row["rank_reason"] = "×".join(signal["reasons"])
        row["score"] = base * prior
        ranked.append(row)
    ranked.sort(key=lambda row: (row["score"], row["base_score"]), reverse=True)
    for index, row in enumerate(ranked, 1):
        row["rank"] = index
    return ranked
