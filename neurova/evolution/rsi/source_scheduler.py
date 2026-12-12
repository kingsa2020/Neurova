# -*- coding: utf-8 -*-
"""sourceWeights 多源候选调度（rsi / eval / external 三臂）。

策略版本里的 ``sourceWeights`` 在这里成为真实行为：跨臂候选按权重分配
调度顺序与配额（smooth weighted round-robin）。本模块同时提供**三臂候选
收集**（``collectSourceCandidates``，读侧唯一实现，状态读面与自动应用臂
共用）。语义边界：

- 收集与调度只做**选择**；应用由 RSI 迭代的 ``autoApplyArms`` 按相位门控
  执行，或走各臂人工批准通道。证据质量门（``requires_manual_review`` /
  无评测 run / patch 门禁链）由 ``auto_apply_policy`` 与各通道把守。
- 某臂无候选时，其份额在现存源上归一——不把调度容量浪费给空臂。
- 容量足够时零权重臂不被饿死：权重管优先级，不制造候选丢失。
- 来源键与策略域校验共用 ``policy.VALID_SOURCE_KEYS``（单一事实源）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from neurova.core.logger import get_logger
from neurova.evolution.rsi.policy import VALID_SOURCE_KEYS

logger = get_logger(__name__)

__all__ = [
    "SourceCandidate",
    "allocateSourceCandidates",
    "collectSourceCandidates",
    "normalizeSourceWeights",
]

#: 来源规范顺序（平票时的确定性次序，也是读面配额键序）。
SOURCE_ORDER = VALID_SOURCE_KEYS

#: SelfImprovementProposer 提案类型 → ChangeRef.kind（仅词表翻译；kind→来源
#: 的唯一事实源是 ``meta_evaluator.sourceForChangeKind``，此处不重复映射）。
_PROPOSAL_TYPE_CHANGE_KIND = {
    "skill_manifest": "skill",
    "action_definition": "code",
    "pr_patch": "patch",
}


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


# ── 三臂候选收集（读侧唯一实现：状态读面与自动应用臂共用）──────────


def collectSourceCandidates(rsi: Any) -> List[SourceCandidate]:
    """收集三臂 PENDING 候选：RSI 参数臂 / eval 文本臂 / external 代码臂。

    每臂读取独立 fail-soft：单臂故障留 warning 并只跳过该臂，不拖没其它臂
    的候选；来源无法归因的提案不猜测，跳过并留痕。
    """
    if rsi is None:
        return []
    candidates: List[SourceCandidate] = []
    candidates.extend(_parameterArmCandidates(rsi))
    candidates.extend(_proposalArmCandidates(rsi))
    candidates.extend(_textArmCandidates(rsi))
    return candidates


def _parameterArmCandidates(rsi: Any) -> List[SourceCandidate]:
    """RSI 参数臂：最近一轮待人工批准的优化提案。"""
    from neurova.evolution.rsi.meta_evaluator import sourceForChangeKind

    try:
        items = list(
            getattr(rsi, "pendingManualOptimizations", lambda: [])() or []
        )
    except Exception as exc:  # noqa: BLE001 - 单臂读取故障只跳过该臂
        logger.warning("RSI 参数臂待批提案读取失败，跳过该臂: %s", exc)
        return []
    source = sourceForChangeKind("parameter") or "rsi"
    candidates: List[SourceCandidate] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        candidateId = str(item.get("optimization_id") or f"rsi-pending-{index + 1}")
        candidates.append(
            SourceCandidate(
                source=source,
                candidateId=candidateId,
                kind="parameter",
                payload=dict(item),
            )
        )
    return candidates


def _proposalArmCandidates(rsi: Any) -> List[SourceCandidate]:
    """SelfImprovementProposer 待批提案：按提案类型翻译成 eval/external 臂。"""
    from neurova.evolution.rsi.meta_evaluator import sourceForChangeKind

    proposer = getattr(rsi, "self_improvement_proposer", None)
    if proposer is None or not hasattr(proposer, "list_pending_proposals"):
        return []
    try:
        proposals = list(proposer.list_pending_proposals() or [])
    except Exception as exc:  # noqa: BLE001 - 单臂读取故障只跳过该臂
        logger.warning("改进提案臂读取失败，跳过该臂: %s", exc)
        return []
    candidates: List[SourceCandidate] = []
    for proposal in proposals:
        proposalId = str(getattr(proposal, "proposal_id", "") or "")
        rawType = getattr(proposal, "proposal_type", "")
        typeValue = str(getattr(rawType, "value", rawType) or "")
        kind = _PROPOSAL_TYPE_CHANGE_KIND.get(typeValue)
        source = sourceForChangeKind(kind) if kind else None
        if not proposalId or not source or not kind:
            logger.warning(
                "提案 %s 来源无法归因（type=%r），跳过调度",
                proposalId or "<无 id>",
                typeValue,
            )
            continue
        metadata = getattr(proposal, "metadata", {}) or {}
        candidates.append(
            SourceCandidate(
                source=source,
                candidateId=proposalId,
                kind=kind,
                payload={
                    "proposal_id": proposalId,
                    "proposal_type": typeValue,
                    "target": str(getattr(proposal, "target", "") or ""),
                    "risk_level": str(getattr(proposal, "risk_level", "") or ""),
                    "created_at": str(getattr(proposal, "created_at", "") or ""),
                    "executor_id": str(
                        (metadata or {}).get("executor_id") or ""
                    ) if isinstance(metadata, dict) else "",
                    "requires_manual_review": bool(
                        isinstance(metadata, dict)
                        and metadata.get("requires_manual_review")
                    ),
                },
            )
        )
    return candidates


def _textArmCandidates(rsi: Any) -> List[SourceCandidate]:
    """eval 文本臂：技能文本进化服务的待审提案（应用按相位门控/人工）。"""
    agentId = str(getattr(rsi, "agent_id", "") or "")
    if not agentId:
        return []
    try:
        from neurova.evolution.eval.service import SkillEvolutionService

        items = SkillEvolutionService(agentId).list_proposals(status="pending")
    except Exception as exc:  # noqa: BLE001 - 单臂读取故障只跳过该臂
        logger.warning("eval 文本臂待审提案读取失败，跳过该臂: %s", exc)
        return []
    candidates: List[SourceCandidate] = []
    for index, item in enumerate(items or []):
        if not isinstance(item, dict):
            continue
        proposalId = str(item.get("proposal_id") or f"eval-pending-{index + 1}")
        costGate = item.get("cost_gate") or {}
        caseGate = item.get("case_gate") or {}
        regressions = (
            list(caseGate.get("regressions") or [])
            if isinstance(caseGate, dict) else []
        )
        candidates.append(
            SourceCandidate(
                source="eval",
                candidateId=proposalId,
                kind="text",
                payload={
                    "proposal_id": proposalId,
                    "skill_id": item.get("skill_id", ""),
                    "artifact_type": item.get("artifact_type", ""),
                    "status": item.get("status", ""),
                    "run_id": str(item.get("run_id") or ""),
                    "baseline_text": str(item.get("baseline_text") or ""),
                    # T1 文本隔离执行面：候选正文随臂载荷过界，影子才能在同一批
                    # golden 上重测（旧提案没有这一键时影子按不适用处理）。
                    "candidate_text": str(item.get("improved_text") or ""),
                    "judge_fallback": str(item.get("judge_fallback") or ""),
                    "requires_manual_review": bool(
                        item.get("requires_manual_review")
                    ),
                    "holdout_improvement": item.get(
                        "holdout_improvement", item.get("heldout_improvement")
                    ),
                    "heldout_improvement": item.get("heldout_improvement"),
                    "case_gate_regressions": regressions,
                    "cost_gate_state": (
                        str(costGate.get("state") or "")
                        if isinstance(costGate, dict) else ""
                    ),
                },
            )
        )
    return candidates
