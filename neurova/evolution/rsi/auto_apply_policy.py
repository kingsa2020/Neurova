# -*- coding: utf-8 -*-
"""RSI 自动应用臂策略：相位门控 + 证据硬门（eval 文本 / external 代码）。

背景（2026-12-11 用户裁定）：RSI 的初衷是无人干预地朝更好方向进化。部署
控制器的阶段语义（phase 2/3/4 = 低/中/高风险自动）此前只被参数臂消费；
本模块把文本臂与代码臂接进同一套相位判据，同时保留**证据质量硬门**——
自动不等于无条件：

- eval 文本：必须来自一次评测运行（``run_id`` 非空、``heldout_improvement``
  为正的数值；采纳提案没有评测证据，不自动）；``requires_manual_review``
  （judge 回退/成本软门）仍只许人工；基线漂移由 ``SkillEvolutionService``
  应用前现查。
- external 代码：按提案 ``risk_level`` 走部署控制器的 ``can_auto_execute``
  （high→phase 4）；PR patch 还要过 ``PrPatchChannel`` 的 G0-G4 门禁链、
  CAS 合入、scope 快照与回滚。skill manifest 缺 ``tool_sequence`` 时不可
  激活，不进入自动通道。
- 每轮有界：总数 ≤ ``AUTO_APPLY_MAX_PER_ROUND``，external ≤ 1，避免单轮
  迭代被单臂拖垮。

人类通道不关闭：不满足相位/证据门的提案留在 PENDING，仍可走治理端点人工
批准。本模块只回答"这条现在能不能自动应用"，不做实际应用。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Tuple

__all__ = [
    "AUTO_APPLY_MAX_PER_ROUND",
    "AUTO_APPLY_MAX_EXTERNAL_PER_ROUND",
    "AUTO_APPROVER_PREFIX",
    "evalAutoEligibility",
    "externalAutoEligibility",
]

#: 单轮迭代自动应用候选总数上限（参数臂之外的两臂合计）。
AUTO_APPLY_MAX_PER_ROUND = 3
#: 单轮 external patch 上限：代码变更 + 门禁链成本高，逐轮单条更可控。
AUTO_APPLY_MAX_EXTERNAL_PER_ROUND = 1
#: 自动档审批人前缀（账本可区分自动与人工；后接 ``:phaseN``）。
AUTO_APPROVER_PREFIX = "auto:rsi"


def evalAutoEligibility(payload: Dict[str, Any]) -> Tuple[bool, str]:
    """eval 文本提案的自动应用资格（纯函数）。

    Returns:
        ``(eligible, reason)``；不合格时 reason 为可读归因。
    """
    if bool((payload or {}).get("requires_manual_review")):
        return False, "requires_manual_review"
    if str((payload or {}).get("judge_fallback") or ""):
        return False, "requires_manual_review"
    if not str((payload or {}).get("run_id") or "").strip():
        return False, "no_eval_run_evidence"
    improvement = (payload or {}).get("holdout_improvement")
    if improvement is None:
        improvement = (payload or {}).get("heldout_improvement")
    if not isinstance(improvement, (int, float)):
        return False, "no_holdout_evidence"
    if float(improvement) <= 0.0:
        return False, "no_positive_holdout_gain"
    return True, ""


def externalAutoEligibility(
    payload: Dict[str, Any],
    *,
    phase: int,
    canAutoExecute: Callable[[str], bool],
) -> Tuple[bool, str]:
    """external 代码提案的自动应用资格（纯函数）。

    只接受 PR patch（``kind == "patch"``）；风险级别未知按 high 处理。
    相位判据复用部署控制器 ``can_auto_execute``，不另造阈值表。
    """
    item = payload or {}
    if str(item.get("kind") or "") != "patch":
        return False, "kind_not_auto_applicable"
    if bool(item.get("requires_manual_review")):
        return False, "requires_manual_review"
    risk = str(item.get("risk_level") or "high").strip().lower()
    if risk not in ("low", "medium", "high"):
        risk = "high"
    if not canAutoExecute(risk):
        return False, f"phase_below_{risk}"
    return True, ""
