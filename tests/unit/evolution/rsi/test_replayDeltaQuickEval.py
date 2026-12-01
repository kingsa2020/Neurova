# -*- coding: utf-8 -*-
"""E2 参数臂重放差分快评——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 E2）：
- 同候选同流差分为 0（确定性：同一输入逐值相等）；
- 劣化候选差分为负（重放真实行为，不靠启发式公式）；
- 改善候选差分为正；
- 非参数族候选（无 tool_memory 参数差）→ 诚实回退启发式并留痕；
- 结局流不足（insufficient_data）→ 诚实回退并留痕；
- 差分用候选新参数 vs 现行参数在同一结局流上重放（同一流）；
- 顺手清理：`generate_optimizations` 每轮只调用一次（结构守卫）。
"""

import pytest

from neurova.evolution.rsi.recursive_ratchet_pruner import Candidate


def _candidate(parameter="tool_memory.success_bonus", current=0.1, new=0.12):
    return Candidate(
        id=f"{parameter}.10",
        name="toward_10pct",
        parameters={"parameter": parameter, "new_value": new,
                    "adjustment_ratio": 0.10},
        complexity=0.1,
        heuristic_score=0.5,
        metadata={"optimization": {
            "system": "tool_memory", "parameter": parameter,
            "current_value": current, "new_value": new,
            "performance": 0.5, "setpoint": 0.15,
        }, "performance": 0.5},
    )


def _streams(n=30):
    """确定性结局流（entries ≥ MIN_ENTRIES=20 实测读数）。

    敏感设计：tool_a 先胜后败、tool_b 先败后胜——success_bonus 幅度决定
    中途排序翻转点的位置（重放对齐分对参数幅度真实敏感，差分非恒 0）。
    """
    half = n // 2
    return {
        "tool_a": [(float(i), i < half) for i in range(n)],
        "tool_b": [(float(i + 0.5), i >= half) for i in range(n)],
    }


class TestReplayDelta:
    def test_same_candidate_same_stream_deterministic(self):
        """同候选同流两次调用逐值相等（确定性，无随机无时钟依赖）。"""
        from neurova.evolution.rsi.replay_delta_quick_eval import (
            makeReplayDeltaQuickEval,
        )

        quickEval = makeReplayDeltaQuickEval(lambda: _streams())
        cand = _candidate()
        first = quickEval(cand)
        second = quickEval(cand)
        assert first is not None
        assert first == second

    def test_improving_candidate_positive_delta(self):
        """改善候选（success_bonus 0.02 → 0.3，排序翻转点前移好工具权重更高）
        差分为正（重放真实行为，不靠启发式公式）。"""
        from neurova.evolution.rsi.replay_delta_quick_eval import (
            makeReplayDeltaQuickEval,
        )

        quickEval = makeReplayDeltaQuickEval(lambda: _streams())
        cand = _candidate(current=0.02, new=0.3)
        delta = quickEval(cand)
        assert delta is not None
        assert delta > 0, f"改善候选差分应为正，实得 {delta}"

    def test_deteriorating_candidate_negative_delta(self):
        """劣化候选（success_bonus 0.3 → 0.02）差分为负。"""
        from neurova.evolution.rsi.replay_delta_quick_eval import (
            makeReplayDeltaQuickEval,
        )

        quickEval = makeReplayDeltaQuickEval(lambda: _streams())
        cand = _candidate(current=0.3, new=0.02)
        delta = quickEval(cand)
        assert delta is not None
        assert delta < 0, f"劣化候选差分应为负，实得 {delta}"

    def test_same_value_delta_zero(self):
        """候选值与现值同值 → 差分 0（同一流同一参数）。"""
        from neurova.evolution.rsi.replay_delta_quick_eval import (
            makeReplayDeltaQuickEval,
        )

        quickEval = makeReplayDeltaQuickEval(lambda: _streams())
        cand = _candidate(current=0.1, new=0.1)
        assert quickEval(cand) == 0.0

    def test_non_parameter_candidate_falls_back(self):
        """非参数族候选（无 tool_memory 参数）→ 诚实回退启发式并留痕。"""
        from neurova.evolution.rsi.replay_delta_quick_eval import (
            makeReplayDeltaQuickEval,
        )

        quickEval = makeReplayDeltaQuickEval(lambda: _streams())
        other = Candidate(
            id="skill.x.10", name="skill_mut",
            parameters={"parameter": "skill.x", "new_value": "v2",
                        "adjustment_ratio": 0.10},
            complexity=0.2, heuristic_score=0.7,
            metadata={"optimization": {
                "system": "skill_system", "parameter": "skill.x",
                "current_value": "v1", "new_value": "v2"}},
        )
        assert quickEval(other) == 0.7  # 回退启发式分

    def test_insufficient_streams_falls_back(self):
        """结局流不足（insufficient_data）→ 诚实回退启发式并留痕。"""
        from neurova.evolution.rsi.replay_delta_quick_eval import (
            makeReplayDeltaQuickEval,
        )

        quickEval = makeReplayDeltaQuickEval(lambda: {"t": [(1.0, True)]})
        cand = _candidate()
        assert quickEval(cand) == cand.heuristic_score

    def test_streams_unavailable_falls_back(self):
        """流供给缺席（None）→ 诚实回退。"""
        from neurova.evolution.rsi.replay_delta_quick_eval import (
            makeReplayDeltaQuickEval,
        )

        quickEval = makeReplayDeltaQuickEval(lambda: None)
        cand = _candidate()
        assert quickEval(cand) == cand.heuristic_score


class TestCleanupStructure:
    def test_generate_optimizations_called_once_per_iteration(self):
        """顺手清理结构守卫：迭代主体里 generate_optimizations 只出现一次
        （历史缺陷：连续两次调用，第二次覆盖第一次，白做一轮全参数遍历）。"""
        import inspect

        from neurova.evolution.rsi.orchestrator import RSIOrchestrator

        source = inspect.getsource(RSIOrchestrator._runIterationBody)
        assert source.count("self.generate_optimizations(") == 1, (
            "迭代主体里 generate_optimizations 出现多次（历史重复调用未清理）"
        )