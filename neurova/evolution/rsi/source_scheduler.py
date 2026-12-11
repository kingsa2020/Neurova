# -*- coding: utf-8 -*-
"""sourceWeights 多源候选调度（rsi / eval / external 三臂）。

策略版本里的 ``sourceWeights`` 在这里成为真实行为：跨臂候选按权重分配
调度顺序与配额（smooth weighted round-robin）。语义边界：

- **只做选择，不做应用**。本模块没有应用入口——eval 文本臂与 external
  代码臂的人工审批红线（``SkillEvolutionService.decide`` 的审批人门、
  ``SelfImprovementProposer.approve_and_apply`` 的 phase 门）保持不变；
  权重只决定"先看哪些、每臂占多少容量"。
- 某臂无候选时，其份额在现存源上归一——不把调度容量浪费给空臂。
- 容量足够时零权重臂不被饿死：权重管优先级，不制造候选丢失。
- 来源键与策略域校验共用 ``policy.VALID_SOURCE_KEYS``（单一事实源）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from neurova.evolution.rsi.policy import VALID_SOURCE_KEYS

__all__ = [
    "SourceCandidate",
    "allocateSourceCandidates",
    "normalizeSourceWeights",
]

#: 来源规范顺序（平票时的确定性次序，也是读面配额键序）。
SOURCE_ORDER = VALID_SOURCE_KEYS


@dataclass(frozen=True)
class SourceCandidate:
    """一个待调度候选（来自某一来源臂）。

    Attributes:
        source: 来源臂，取值 ``VALID_SOURCE_KEYS``。
        candidateId: 该臂内可寻址的提案/优化 ID。
        kind: 变更类型（parameter/text/skill/patch 等，供调用侧辨识）。
        payload: 原始提案载荷（只读调度，不做应用）。
    """

    source: str
    candidateId: str
    kind: str
    payload: Dict[str, Any] = field(default_factory=dict)


def normalizeSourceWeights(
    weights: Optional[Dict[str, Any]], presentSources: Sequence[str]
) -> Dict[str, float]:
    """把策略权重归一化到**现存来源**上（缺省/全零 → 均分）。"""
    presentSet = {str(source) for source in presentSources}
    present = [source for source in SOURCE_ORDER if source in presentSet]
    if not present:
        return {}
    raw: Dict[str, float] = {}
    for source in present:
        try:
            value = float((weights or {}).get(source, 0.0))
        except (TypeError, ValueError):
            value = 0.0
        raw[source] = value if value > 0.0 else 0.0
    total = sum(raw.values())
    if total <= 0.0:
        equal = 1.0 / len(present)
        return {source: equal for source in present}
    return {source: raw[source] / total for source in present}


def allocateSourceCandidates(
    candidates: Sequence[SourceCandidate],
    weights: Optional[Dict[str, Any]],
    *,
    limit: int,
) -> Dict[str, Any]:
    """按来源权重分配候选的调度顺序与配额（纯函数，确定性）。

    Args:
        candidates: 三臂候选的输入序；同臂内保持输入顺序。
        weights: 策略来源权重（可为 None / 不完整，按现存源归一）。
        limit: 本轮最多调度多少条；<=0 返回空调度。

    Returns:
        ``{"order": [...], "quota": {source: count}, "weights": {source: w}}``；
        ``weights`` 是归一化后的取值，供读面暴露真实生效权重。

    Raises:
        ValueError: 候选来源不在 ``VALID_SOURCE_KEYS``（不静默丢弃）。
    """
    if limit <= 0:
        return {"order": [], "quota": {}, "weights": {}}
    groups: Dict[str, List[SourceCandidate]] = {}
    for candidate in candidates:
        if candidate.source not in VALID_SOURCE_KEYS:
            raise ValueError(
                f"非法候选来源 {candidate.source!r}，只接受 {VALID_SOURCE_KEYS}"
            )
        groups.setdefault(candidate.source, []).append(candidate)
    present = [source for source in SOURCE_ORDER if groups.get(source)]
    normalized = normalizeSourceWeights(weights, present)
    totalWeight = sum(normalized.values()) or 1.0
    current = {source: 0.0 for source in present}
    cursor = {source: 0 for source in present}
    order: List[SourceCandidate] = []
    quota = {source: 0 for source in present}
    while len(order) < limit:
        selectable = [
            source for source in present if cursor[source] < len(groups[source])
        ]
        if not selectable:
            break
        for source in present:
            current[source] += normalized[source]
        # 平票取规范顺序靠前者，保证同一输入永远同一调度序。
        winner = max(selectable, key=lambda source: current[source])
        current[winner] -= totalWeight
        order.append(groups[winner][cursor[winner]])
        cursor[winner] += 1
        quota[winner] += 1
    return {"order": order, "quota": quota, "weights": normalized}
