# -*- coding: utf-8 -*-
"""P4-1 多臂协同世代规划器判据（Harness^N §3.2）。

钉住：
1. 参数/文本/代码三臂候选可打进同一世代计划（打包）；
2. 同参数、同技能、同文件互斥 → 拆到后续计划（冲突检测 + 拆分）；
3. 单代容量上限生效且顺序确定（同一输入永远同一分组）；
4. 未知臂类型显式拒绝（不静默丢弃）。
"""

from __future__ import annotations

import pytest

from neurova.evolution.harnessn.planner import (
    ArmChange,
    planMultiArmGenerations,
)


def _change(candidateId: str, kind: str, targetKey: str, **payload) -> ArmChange:
    source = {"parameter": "rsi", "text": "eval", "patch": "external"}.get(
        kind, "unknown"
    )
    return ArmChange(
        candidateId=candidateId,
        source=source,
        kind=kind,
        targetKey=targetKey,
        payload=dict(payload),
    )


def testPackagesThreeArmsIntoOneGeneration():
    changes = [
        _change("opt-1", "parameter", "tool_memory.success_bonus", new_value=0.2),
        _change("evo-1", "text", "skill:demo", skill_id="demo"),
        _change("pr-1", "patch", "file:neurova/context/rules_sections.py"),
    ]
    plans = planMultiArmGenerations(changes)

    assert len(plans) == 1
    plan = plans[0]
    assert [change.candidateId for change in plan.changes] == ["opt-1", "evo-1", "pr-1"]
    assert plan.arms == ("parameter", "text", "patch")
    assert plan.conflicts == ()


def testConflictsSplitIntoFollowingPlans():
    changes = [
        _change("opt-1", "parameter", "tool_memory.success_bonus"),
        _change("evo-1", "text", "skill:demo"),
        _change("pr-1", "patch", "file:neurova/context/rules_sections.py"),
        _change("evo-2", "text", "skill:demo"),
        _change("pr-2", "patch", "file:neurova/context/rules_sections.py"),
    ]
    plans = planMultiArmGenerations(changes)

    assert len(plans) == 2
    assert [c.candidateId for c in plans[0].changes] == ["opt-1", "evo-1", "pr-1"]
    assert [c.candidateId for c in plans[1].changes] == ["evo-2", "pr-2"]
    assert {item[0] for item in plans[1].conflicts} == {"evo-2", "pr-2"}
    assert all("text:skill:demo" in item[2] or "patch:file:" in item[2]
               for item in plans[1].conflicts)


def testCapacitySplitsDeterministically():
    changes = [
        _change("opt-1", "parameter", "tool_memory.success_bonus"),
        _change("evo-1", "text", "skill:a"),
        _change("evo-2", "text", "skill:b"),
        _change("evo-3", "text", "skill:c"),
    ]
    first = planMultiArmGenerations(changes, maxPerGeneration=2)
    second = planMultiArmGenerations(changes, maxPerGeneration=2)

    assert [[c.candidateId for c in plan.changes] for plan in first] == [
        ["opt-1", "evo-1"],
        ["evo-2", "evo-3"],
    ]
    assert [[c.candidateId for c in plan.changes] for plan in second] == [
        [c.candidateId for c in plan.changes] for plan in first
    ]


def testUnknownKindRejected():
    with pytest.raises(ValueError, match="不支持"):
        planMultiArmGenerations([_change("skill-1", "skill", "skill:demo")])
