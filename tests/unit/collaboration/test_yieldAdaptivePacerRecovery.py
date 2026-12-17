# -*- coding: utf-8 -*-
"""adaptive_pacer 不得把模型永久锁死。

2026-12-17 kai 现场：一次失败（openference 429 → AMD 陈旧模型 400）把
`pacing_stats.success_rate` 记成 0/1=0.0；之后每一轮都在 Layer 3b 判
`adaptive_pacer` 让位，等待期又不会产生新的完成回填，10 次等待后挂起。
**失败的回合永远没有机会变成功**——统计成了只降不升的死锁。

三条判据（都打在真 `GlanceYieldChecker` / 真 `requestYieldGate` 上）：
1. 最小样本：一次失败不足以判"模型坏"，不能触发节律闸；
2. 滚动窗口：旧失败要被新成功挤出，而不是按全生命周期累计；
3. 等待后探针：即使窗口内成功率确实低，也只等一次就放行本轮取得真实结果，
   否则统计永远等不到下一次成功回填。
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from neurova.agent.turn_coordinator import (
    YieldWaitPolicy,
    requestYieldGate,
    resolveTurnModelName,
)
from neurova.collaboration.glance_yield_rules import GlanceYieldChecker


def _checkerWithOutcomes(outcomes):
    checker = GlanceYieldChecker()
    checker._pacing_stats["model-a"] = {
        "total_ops": len(outcomes),
        "successful_ops": sum(outcomes),
        "success_rate": (sum(outcomes) / len(outcomes)) if outcomes else 1.0,
        "recent_outcomes": list(outcomes),
    }
    return checker


class TestAdaptivePacerSampleAndWindow:
    def testSingleFailureDoesNotTriggerThePacer(self):
        checker = GlanceYieldChecker()
        checker.record_operation_complete(
            "agent-a", "op-1", success=False, modelName="model-a"
        )

        decision = checker._check_adaptive_pacer("agent-a", "model-a")

        assert decision.should_yield is False, (
            "一次失败就把成功率记成 0/1 并永久让位——失败的回合再没有机会变成功"
        )

    def testThreeRecentFailuresStillTriggerThePacer(self):
        """最小样本不是关闸：连续三次失败仍要减速。"""
        checker = _checkerWithOutcomes([False, False, False])

        decision = checker._check_adaptive_pacer("agent-a", "model-a")

        assert decision.should_yield is True
        assert decision.details["success_rate"] == 0.0

    def testOldFailuresDropOutOfTheRollingWindow(self):
        """窗口内 4 败 6 胜 = 0.6；全生命周期 6/16 = 0.375——判据必须读窗口。"""
        checker = GlanceYieldChecker()
        for _ in range(10):
            checker.record_operation_complete(
                "agent-a", "op-f", success=False, modelName="model-a"
            )
        for _ in range(6):
            checker.record_operation_complete(
                "agent-a", "op-s", success=True, modelName="model-a"
            )

        stats = checker._pacing_stats["model-a"]
        assert stats["total_ops"] == 16
        assert stats["successful_ops"] == 6
        assert stats["success_rate"] == 0.6, (
            f"成功率仍按全生命周期累计（{stats['success_rate']}）——旧失败挤不出去"
        )
        assert checker._check_adaptive_pacer("agent-a", "model-a").should_yield is False


class TestTurnModelAttribution:
    def testExplicitRequestWins(self):
        agent = SimpleNamespace(_current_model_name=lambda: "cfg-model")
        assert resolveTurnModelName(agent, "chosen-model") == "chosen-model"

    def testMissingClientModelFallsBackToAgentConfig(self):
        agent = SimpleNamespace(_current_model_name=lambda: "cfg-model")
        assert resolveTurnModelName(agent, "") == "cfg-model"

    def testConfigReadWhenAgentHelperIsAbsent(self):
        agent = SimpleNamespace(
            config=SimpleNamespace(llm_config=SimpleNamespace(model="cfg-fallback"))
        )
        assert resolveTurnModelName(agent, "") == "cfg-fallback"


class TestAdaptivePacerProbeThroughGate:
    def _bind(self, monkeypatch, checker):
        monkeypatch.setattr(
            "neurova.collaboration.glance_yield_rules._glance_checker_instance",
            checker,
            raising=False,
        )

    def testPacerWaitsOnceThenLetsTheTurnProbe(self, monkeypatch):
        """低成功率只换一次等待，不能把本轮 10 次等待后直接挂起。"""
        checker = _checkerWithOutcomes([False, False, False])
        self._bind(monkeypatch, checker)

        outcome = asyncio.run(
            requestYieldGate(
                agentId="agent-a",
                modelName="model-a",
                sessionId="",
                userInput="恢复探测",
                policy=YieldWaitPolicy(maxAttempts=10, capSeconds=0.05),
            )
        )

        assert outcome.proceeded is True, (
            f"pacer 仍把回合挂起了（reason={outcome.parkReason} attempts={outcome.attempts}）"
        )
        assert outcome.attempts == 2, "pacer 应在一次等待后的第二次判定放行探针"
        assert outcome.waitedSeconds >= 0.05

    def testPacerProbeDoesNotBypassTheRateLimitLayer(self, monkeypatch):
        """跳过 pacer 只是不重复等它；Layer 4 的限速冷却仍必须挡住本轮。"""
        checker = _checkerWithOutcomes([False, False, False])
        checker._rate_limited_agents["agent-a"] = time.time() + 60
        self._bind(monkeypatch, checker)

        outcome = asyncio.run(
            requestYieldGate(
                agentId="agent-a",
                modelName="model-a",
                sessionId="",
                userInput="限速仍在",
                policy=YieldWaitPolicy(maxAttempts=3, capSeconds=0.05),
            )
        )

        assert outcome.proceeded is False
        assert outcome.parkReason == "collision_detected", (
            f"pacer 探针顺带绕过了限速层（parkReason={outcome.parkReason}）"
        )
