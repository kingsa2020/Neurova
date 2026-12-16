# -*- coding: utf-8 -*-
"""B1 问题投影账——世代账本到「问题 → 历史尝试序列」的纯投影。

（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 B1）

设计要点：

- **纯投影、零持久化**：输入 ``List[EvolutionGeneration]``（调用方由
  ``GenerationLedger.listAll()`` 现算传入），本模块不落任何文件、不持有账本
  引用，输出即用即弃。
- **隔离硬门（构造强制）**：``ownerAgentId`` 是必填关键字参数，只投影归属
  当前 agent 的世代；无主旧行（A0 之前无归属字段的档案）fail-closed 排除并
  以 ``excludedLegacy`` 计数留痕，不冒充本 agent 证据；他 agent 行同样排除。
- **分组键（参数臂机械可判）**：``(ownerAgentId, targetId, parameter, 方向)``。
  归属已在构造期收窄为单一 owner，组内键退化为 ``(targetId, parameter,
  方向)``；参数名与方向取自 ``ChangeRef.ref``（``"{parameter}: {current} ->
  {new}"``，字段事实源在账本，不在投影层另造）。**诚实边界**：这是机械键，
  不是 LLM 根因假设——语义级归并随批六 F4 另批实施。
- **有界读面**：``readoutForPrompt(maxChars)`` 按「回滚数降序 → 最近失败优先」
  排序输出，超预算截断处显式 ``…（截断）``，不给无界注入留门。

消费方：批二 B2（文本臂变异上下文注入）、批三 C1（I_1 历史证据打分）。
"""

from typing import Any, Dict, List, Optional, Tuple

from neurova.evolution.rsi.generation_ledger import (
    EvolutionGeneration,
    normalizePolicyContext,
    samePolicyContext,
)

# 方向符号：由 ref 中 current -> new 的数值比较机械判定。
_DIRECTION_UP = "up"
_DIRECTION_DOWN = "down"
_DIRECTION_FLAT = "flat"
_DIRECTION_UNKNOWN = "unknown"

# 失败尝试判据：世代终态或注记回滚任一命中即计（A2 注记缺席不漏计）。
_STATUS_REJECTED = "rejected"
_STATUS_ROLLED_BACK = "rolledBack"

_TRUNCATION_MARKER = "…（截断）"


def _parseRefDirection(ref: str) -> Tuple[str, str]:
    """从 ``ChangeRef.ref`` 机械解析（parameter, direction）。

    ref 契约：``"{parameter}: {current} -> {new}"``（见
    ``GenerationOrchestrator._changeRefFor``）。不可解析时方向诚实落
    ``unknown``，参数名取冒号前段（无冒号取全文），不编造、不抛错。
    """
    text = str(ref or "").strip()
    if not text:
        return "", _DIRECTION_UNKNOWN
    if ":" in text:
        parameter, _, tail = text.partition(":")
        parameter = parameter.strip()
    else:
        parameter, tail = text, ""
    if "->" not in tail:
        return parameter, _DIRECTION_UNKNOWN
    current, _, new = tail.partition("->")
    try:
        current_value = float(current.strip())
        new_value = float(new.strip())
    except ValueError:
        return parameter, _DIRECTION_UNKNOWN
    if new_value > current_value:
        return parameter, _DIRECTION_UP
    if new_value < current_value:
        return parameter, _DIRECTION_DOWN
    return parameter, _DIRECTION_FLAT


def _isRollbackAttempt(status: str, observedOutcome: Dict[str, Any]) -> bool:
    rolled = observedOutcome.get("rolledBack")
    if rolled is True:
        return True
    return str(status) == _STATUS_ROLLED_BACK


def _isPositiveHit(observedOutcome: Dict[str, Any]) -> bool:
    rate = observedOutcome.get("hitRate")
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        return False
    return rate > 0


def _isFailedAttempt(status: str, observedOutcome: Dict[str, Any]) -> bool:
    if _isRollbackAttempt(status, observedOutcome):
        return True
    return str(status) == _STATUS_REJECTED


def _formatOutcome(outcome: Dict[str, Any]) -> str:
    if not outcome:
        return ""
    return " ".join(f"{key}={outcome[key]!s}" for key in sorted(outcome))


class _ProblemGroup:
    """一个问题的归并结果（构造期累积，读面输出纯 dict）。"""

    __slots__ = ("targetId", "parameter", "direction", "attempts")

    def __init__(self, targetId: str, parameter: str, direction: str) -> None:
        self.targetId = targetId
        self.parameter = parameter
        self.direction = direction
        self.attempts: List[Dict[str, Any]] = []

    @property
    def rollbackCount(self) -> int:
        return sum(
            1
            for a in self.attempts
            if _isRollbackAttempt(a["status"], a["observedOutcome"])
        )

    @property
    def hitCount(self) -> int:
        return sum(
            1 for a in self.attempts if _isPositiveHit(a["observedOutcome"])
        )

    @property
    def lastFailureNo(self) -> int:
        failed = [
            a["generationNo"]
            for a in self.attempts
            if _isFailedAttempt(a["status"], a["observedOutcome"])
        ]
        return max(failed) if failed else -1

    def sortKey(self) -> Tuple[int, int, str, str, str]:
        # 读面优先序（单一事实源，groupProblems 与 readoutForPrompt 共用）：
        # 回滚数降序 → 最近失败优先 → 键序确定性兜底。
        return (
            -self.rollbackCount,
            -self.lastFailureNo,
            self.targetId,
            self.parameter,
            self.direction,
        )

    def to_dict(self, ownerAgentId: str) -> Dict[str, Any]:
        last = self.attempts[-1] if self.attempts else None
        return {
            "ownerAgentId": ownerAgentId,
            "targetId": self.targetId,
            "parameter": self.parameter,
            "direction": self.direction,
            "attempts": self.attempts,
            "attemptCount": len(self.attempts),
            "hitCount": self.hitCount,
            "rollbackCount": self.rollbackCount,
            "lastOutcome": dict(last["observedOutcome"]) if last else {},
            "lastStatus": str(last["status"]) if last else "",
        }

    def readoutLine(self) -> str:
        parts = [
            f"- {self.parameter}({self.direction})",
            f"尝试{len(self.attempts)}",
            f"回滚{self.rollbackCount}",
            f"命中{self.hitCount}",
        ]
        last = self.attempts[-1] if self.attempts else None
        if last is not None:
            parts.append(f"末态{last['status']}")
            brief = _formatOutcome(last["observedOutcome"])
            if brief:
                parts.append(brief)
            # 「试过什么」的本体：最近失败尝试的假设（变异器须避开的已证伪
            # 方案）；无失败时取最近尝试。截断有界，随行内联。
            anchor = None
            for attempt in reversed(self.attempts):
                if _isFailedAttempt(attempt["status"], attempt["observedOutcome"]):
                    anchor = attempt
                    break
            if anchor is None:
                anchor = last
            rationale = str(anchor.get("rationale") or "").strip()
            if rationale:
                parts.append(f"假设={rationale[:80]}")
        return " ".join(parts)


class ProblemLedger:
    """问题投影账（纯投影）：把线性世代重整为「问题 → 历史尝试序列」。

    每问题读面：``{ownerAgentId, targetId, parameter, direction, attempts,
    attemptCount, hitCount, rollbackCount, lastOutcome, lastStatus}``；
    ``attempts`` 为逐变更尝试记录 ``{generationNo, rationale, predictedTargets,
    observedOutcome, verdict, decision, status, policyContext, samePolicyContext}``，
    时间升序（账本序 = generationNo 升序），失败尝试完整保留。
    ``samePolicyContext`` 三态：True 同期 / False 跨期 / None 未知（缺当前上下文
    或无来源旧行）；跨期判定单源在 ``generation_ledger.samePolicyContext``。
    """

    def __init__(
        self,
        generations: List[Any],
        *,
        ownerAgentId: Optional[str] = None,
        currentPolicyContext: Optional[Dict[str, Any]] = None,
    ) -> None:
        owner = str(ownerAgentId or "").strip()
        if not owner:
            raise ValueError(
                "ProblemLedger 构造必须强制 ownerAgentId（隔离硬门，"
                "缺归属的投影会把跨 agent 尝试并成同一问题组）"
            )
        self._ownerAgentId = owner
        self._currentPolicyContext = normalizePolicyContext(currentPolicyContext)
        self._excludedLegacy = 0
        self._groups: Dict[Tuple[str, str, str], _ProblemGroup] = {}
        for row in generations:
            gen = self._coerceGeneration(row)
            rowOwner = str(gen.ownerAgentId or "").strip()
            if rowOwner != owner:
                # fail-closed：无主旧行计数留痕；他 agent 行排除不计数。
                if not rowOwner:
                    self._excludedLegacy += 1
                continue
            self._projectGeneration(gen)

    @staticmethod
    def _coerceGeneration(row: Any) -> EvolutionGeneration:
        if isinstance(row, EvolutionGeneration):
            return row
        if isinstance(row, dict):
            return EvolutionGeneration.from_dict(row)
        raise ValueError(f"非法世代输入（须为 EvolutionGeneration 或其 dict）: {row!r}")

    def _projectGeneration(self, gen: EvolutionGeneration) -> None:
        verdictMap = {
            str(name): str(v.state) for name, v in (gen.verdicts or {}).items()
        }
        decision = gen.decision.to_dict() if gen.decision is not None else None
        # 时间升序：先按代号排序，再按代内变更顺序展开（逐变更粒度）。
        for change in gen.changes or []:
            parameter, direction = _parseRefDirection(change.ref)
            key = (str(change.targetId), parameter, direction)
            group = self._groups.get(key)
            if group is None:
                group = _ProblemGroup(str(change.targetId), parameter, direction)
                self._groups[key] = group
            group.attempts.append(
                {
                    "generationNo": int(gen.generationNo),
                    "rationale": str(change.rationale or ""),
                    "predictedTargets": list(change.predictedTargets or []),
                    "observedOutcome": dict(change.observedOutcome or {}),
                    "verdict": dict(verdictMap),
                    "decision": decision,
                    "status": str(gen.status),
                    "policyContext": normalizePolicyContext(gen.policyContext),
                    "samePolicyContext": samePolicyContext(
                        gen.policyContext, self._currentPolicyContext
                    ),
                }
            )

    @property
    def ownerAgentId(self) -> str:
        return self._ownerAgentId

    @property
    def excludedLegacy(self) -> int:
        """无主旧行（fail-closed 排除）计数留痕。"""
        return self._excludedLegacy

    def _sortedGroups(self) -> List[_ProblemGroup]:
        return sorted(self._groups.values(), key=lambda g: g.sortKey())

    def groupProblems(self) -> List[Dict[str, Any]]:
        """全部问题组（读面优先序，见 ``_ProblemGroup.sortKey``）。"""
        return [g.to_dict(self._ownerAgentId) for g in self._sortedGroups()]

    def readoutForPrompt(self, maxChars: int) -> str:
        """有界投影文本：超预算截断并显式标注，不给无界注入留门。

        排序与 ``groupProblems()`` 同源（回滚数降序 → 最近失败优先）；
        空投影返回空串（空账本不是异常）；``maxChars`` 须为正整数。
        """
        if not isinstance(maxChars, int) or isinstance(maxChars, bool) or maxChars <= 0:
            raise ValueError(f"maxChars 须为正整数，收到 {maxChars!r}")
        lines = [g.readoutLine() for g in self._sortedGroups()]
        if not lines:
            return ""
        current = ""
        truncated = False
        for line in lines:
            candidate = line if not current else f"{current}\n{line}"
            if len(candidate) <= maxChars:
                current = candidate
                continue
            truncated = True
            break
        if not truncated:
            return current
        if len(current) + len(_TRUNCATION_MARKER) > maxChars:
            current = current[: maxChars - len(_TRUNCATION_MARKER)].rstrip()
        if not current:
            return _TRUNCATION_MARKER[:maxChars]
        return f"{current}{_TRUNCATION_MARKER}"
