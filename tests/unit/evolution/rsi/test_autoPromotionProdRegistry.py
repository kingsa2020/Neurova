# -*- coding: utf-8 -*-
"""A17-01：生产注册表 + phase=2 自动应用必须落同源世代裁决并走完金丝雀闭环。

根因（改前实证）：生产注册表 _FIRST_BATCH_TARGETS 的 rsi.parameterFamily 是
approval 档（无任何 auto 档），`_openAndShadow` 只在 `_decisionKindFor(roundNo)
== "auto"` 时 recordDecision；phase=2 自动通道应用完参数后调用
`onAutoApplyOutcome` → `_settlePostApply`，但世代仍停在 gated，开窗条件
`applied_count>=1 and gen.status == CANARY` 永不成立——参数已上线却无裁决、
无金丝雀观测窗、无晋升也无自动回滚。旧演练注入了测试专用 auto 档注册表，
绕开生产装配点掩盖了缺口。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from neurova.cognitive_layers.memory_layer.modules.emotion_module import EmotionModule
from neurova.cognitive_layers.memory_layer.sleep import SleepConsolidation
from neurova.cognitive_layers.memory_layer.tool_memory_integration import ToolMemoryIntegration
from neurova.evolution.closed_loop import AdaptiveToolWeights
from neurova.evolution.experience_feedback import ExperienceFeedback
from neurova.evolution.rsi.gate_verdict import STATE_PASSED, GateVerdict
from neurova.evolution.rsi.generation_ledger import GenerationLedger, GenerationStatus
from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
from neurova.evolution.rsi.orchestrator import RSIOrchestrator
from neurova.evolution.rsi.shadow_verify import ShadowRunResult
from neurova.evolution.rsi.survival_probe import CRITERION_ORDER


class _StubShadowVerify:
    def __init__(self, *, tmpRoot: Path):
        self._tmpRoot = tmpRoot
        self._tmpRoot.mkdir(parents=True, exist_ok=True)

    def verify(self, change) -> ShadowRunResult:
        verdicts = {
            name: GateVerdict.passed(f"{name} 通过（桩）") for name in CRITERION_ORDER
        }
        verdicts["parameterApply"] = GateVerdict.passed("parameterApply 通过（桩）")
        verdicts["g2Business"] = GateVerdict.passed("g2Business 通过（桩）")
        verdicts["g3Regression"] = GateVerdict.passed("g3Regression 通过（桩）")
        return ShadowRunResult(
            changeId=change.changeId,
            kind=change.kind,
            verdicts=verdicts,
            overall=STATE_PASSED,
            durationMs=0,
            dataRoot=str(self._tmpRoot),
            workspace="stub",
        )


def _buildOrchestrator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RSIOrchestrator:
    path = tmp_path / "governance_settings.json"
    path.write_text(json.dumps({
        "rsi_phase": 2,
        "conversation_rules_enabled": False,
    }), encoding="utf-8")
    monkeypatch.setenv("NEUROVA_GOVERNANCE_SETTINGS", str(path))
    monkeypatch.delenv("NEUROVA_EVOLUTION_GENERATIONS", raising=False)
    weights = AdaptiveToolWeights()
    for _ in range(7):
        weights.update_weight("web_fetch", True)
    for _ in range(3):
        weights.update_weight("web_fetch", False)
    return RSIOrchestrator(
        sleep_system=SleepConsolidation(),
        emotion_system=EmotionModule(),
        experience_system=ExperienceFeedback(),
        tool_memory_system=ToolMemoryIntegration(
            memory_layer=None,
            muscle_memory=None,
            tool_weights=weights,
            confidence_threshold=0.8,
            temperature_threshold=30.0,
            muscle_memory_threshold=0.85,
        ),
        agent_id="a17-01-prod-registry",
    )


def _threshold(orch: RSIOrchestrator) -> float:
    return {
        p.name: p.current_value
        for p in orch.integration_manager.get_optimizable_parameters()["tool_memory"]
    }["muscle_memory_threshold"]


def testProductionRegistryHasNoAutoTier():
    from neurova.evolution.rsi.target_registry import get_target_registry

    target = get_target_registry().get("rsi.parameterFamily")
    assert target.gateLevel == "approval", "前置：生产注册表参数族是审批档，非 auto"
    autoTargets = get_target_registry().listByGateLevel("auto")
    assert autoTargets == [], f"生产注册表现状应无 auto 档：{autoTargets}"


class TestProductionRegistryPhaseTwoAutoLoop:
    def testAutoApplyRecordsDecisionOpensCanaryAndPromotes(self, tmp_path, monkeypatch):
        from neurova.evolution.rsi.target_registry import get_target_registry

        orch = _buildOrchestrator(tmp_path, monkeypatch)
        genOrch = GenerationOrchestrator(
            rsiOrchestrator=orch,
            ledger=GenerationLedger(),
            registry=get_target_registry(),
            shadowVerify=_StubShadowVerify(tmpRoot=tmp_path / "shadow"),
            canaryWindowSeconds=0.05,
        )
        orch.generationOrchestrator = genOrch

        result = orch.run_iteration()
        assert result["applied_count"] >= 1, "前置：phase=2 自动应用参数"
        gen = genOrch.generationForRound(1)
        assert gen is not None
        assert gen.status == GenerationStatus.CANARY.value, (
            f"自动应用后世代停在 {gen.status}：未落实与人工同源的裁决，金丝雀观测窗缺席"
        )
        assert gen.decision is not None and gen.decision.kind == "auto", (
            f"自动通道裁决缺失或类型错误：{gen.decision}"
        )
        assert gen.decision.approver == ""
        assert genOrch.canaryReadout()["count"] == 1, "自动应用后未开启观测窗"

        time.sleep(0.08)
        settled = genOrch.observeOpenCanaries({"measure_state": "measured", "gain": 0.0})
        assert settled and settled[0].status == GenerationStatus.DEPLOYED.value, (
            f"生产注册表 + phase=2 自动晋升未落地：{settled}"
        )
        assert settled[0].deployment is not None and settled[0].deployment.promotedAt
        assert genOrch.generationLedger().currentBaseline().generationNo == 1

    def testAutoApplyCanaryNegativeGainRollsBack(self, tmp_path, monkeypatch):
        from neurova.evolution.rsi.target_registry import get_target_registry

        orch = _buildOrchestrator(tmp_path, monkeypatch)
        genOrch = GenerationOrchestrator(
            rsiOrchestrator=orch,
            ledger=GenerationLedger(),
            registry=get_target_registry(),
            shadowVerify=_StubShadowVerify(tmpRoot=tmp_path / "shadow"),
            canaryWindowSeconds=0,
        )
        orch.generationOrchestrator = genOrch

        # 第 1 代：自动应用 + 窗长 0 即刻晋升为父代基线
        first = orch.run_iteration()
        assert first["applied_count"] >= 1
        gen1 = genOrch.generationForRound(1)
        assert gen1.status == GenerationStatus.DEPLOYED.value, gen1.status

        # 第 2 代：切长窗观测 → 自动应用后进入 CANARY；负增益越界触发自动回滚
        genOrch._canaryWindowSeconds = 60
        parentParam = _threshold(orch)
        second = orch.run_iteration()
        assert second["applied_count"] >= 1
        applied = _threshold(orch)
        assert applied != parentParam, "前置：参数已自动应用"
        gen2 = genOrch.generationForRound(2)
        assert gen2.status == GenerationStatus.CANARY.value, (
            "前置：自动通道落裁决并开观测窗，才可能触发自动回滚"
        )

        settled = genOrch.canaryCheckpoint(2, {"gain": -0.5})
        assert settled.status == GenerationStatus.ROLLED_BACK.value, (
            f"金丝雀越界未自动回滚：{settled.status}"
        )
        assert settled.deployment.rolledBackTo == 1
        assert _threshold(orch) == parentParam, "回滚后参数未恢复到应用前快照"
        assert genOrch.generationLedger().currentBaseline().generationNo == 1
