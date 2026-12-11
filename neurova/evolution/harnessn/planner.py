# -*- coding: utf-8 -*-
"""P4-1 多臂协同世代规划器（Harness^N §3.2）。

一期各臂（RSI 参数 / 文本技能 / 外部代码）独立产候选；本模块把候选按
**冲突域**打包进同一世代计划：

- 冲突域：同参数名、同技能、同目标文件互斥——同域候选不得同代落地，
  冲突项拆到后续计划（确定性 first-fit，输入序即调度序）；
- 容量上限：单代最多 ``maxPerGeneration`` 条，超限同样拆代；
- 谱系归一是调用侧职责：本模块只输出计划，不碰世代账本。

未知臂类型显式抛 ``ValueError``——不静默丢弃候选。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Tuple

__all__ = [
    "ArmChange",
    "DEFAULT_MAX_PER_GENERATION",
    "JointGenerationPlan",
    "SUPPORTED_ARM_KINDS",
    "planMultiArmGenerations",
]

#: P4-1 打包支持的臂类型（skill manifest 无生效/验证通道，由调用侧排除）。
SUPPORTED_ARM_KINDS = ("parameter", "text", "patch")

#: 单代默认容量上限（参数候选通常 ≤3，留出跨臂余量）。
DEFAULT_MAX_PER_GENERATION = 8


@dataclass(frozen=True)
class ArmChange:
    """一条待打包的臂候选（规划器输入单元）。"""

    candidateId: str
    source: str
    kind: str
    targetKey: str
    payload: Dict[str, Any]


@dataclass(frozen=True)
class JointGenerationPlan:
    """一个多臂世代计划。

    Attributes:
        planIndex: 计划序号（0 = 本轮的活跃世代）。
        changes: 本代打包的候选（输入序）。
        arms: 本代涉及的臂类型（首次出现序）。
        conflicts: 被拆到本计划的冲突项
            ``(candidateId, conflictsWith, conflictKey)``；容量拆分不含冲突。
    """

    planIndex: int
    changes: Tuple[ArmChange, ...]
    arms: Tuple[str, ...]
    conflicts: Tuple[Tuple[str, str, str], ...]


def planMultiArmGenerations(
    changes,
    *,
    maxPerGeneration: int = DEFAULT_MAX_PER_GENERATION,
):
    """把候选打包成若干世代计划（纯函数、确定性）。

    Args:
        changes: ``ArmChange`` 序列；同域候选按输入序拆到后续计划。
        maxPerGeneration: 单代容量上限（≥1）。

    Returns:
        ``list[JointGenerationPlan]``；首个计划为本轮活跃世代。

    Raises:
        ValueError: 未知臂类型 / 非正容量（不静默丢弃）。
    """
    if int(maxPerGeneration) < 1:
        raise ValueError(f"maxPerGeneration 必须 ≥1，实为 {maxPerGeneration!r}")
    limit = int(maxPerGeneration)
    lanes = []  # [{changes: [...], keys: {conflictKey: candidateId}, conflicts: [...]}]
    for change in changes:
        kind = str(getattr(change, "kind", "") or "")
        if kind not in SUPPORTED_ARM_KINDS:
            raise ValueError(
                f"不支持的臂类型 {kind!r}（合法 {SUPPORTED_ARM_KINDS}）"
            )
        key = f"{kind}:{getattr(change, 'targetKey', '')}"
        existingIndex = next(
            (index for index, lane in enumerate(lanes) if key in lane["keys"]),
            None,
        )
        start = 0 if existingIndex is None else existingIndex + 1
        destination = next(
            (lane for lane in lanes[start:] if len(lane["changes"]) < limit),
            None,
        )
        if destination is None:
            destination = {"changes": [], "keys": {}, "conflicts": []}
            lanes.append(destination)
        destination["changes"].append(change)
        destination["keys"][key] = str(change.candidateId)
        if existingIndex is not None:
            destination["conflicts"].append(
                (
                    str(change.candidateId),
                    str(lanes[existingIndex]["keys"][key]),
                    key,
                )
            )
    plans = []
    for index, lane in enumerate(lanes):
        arms: list = []
        for change in lane["changes"]:
            if change.kind not in arms:
                arms.append(change.kind)
        plans.append(
            JointGenerationPlan(
                planIndex=index,
                changes=tuple(lane["changes"]),
                arms=tuple(arms),
                conflicts=tuple(lane["conflicts"]),
            )
        )
    return plans
