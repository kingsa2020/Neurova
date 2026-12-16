# -*- coding: utf-8 -*-
"""尝试级策略来源（policyContext）与跨期证据隔离——红→绿判据。

覆盖：
- 策略来源归一与同期/跨期三态判据（True/False/None，未知不冒充跨期）；
- 世代账本开代落 policyContext 并跨落盘读回；v2 旧档（无该键）读回为空；
- ProblemLedger 逐尝试带 policyContext 与 samePolicyContext（相对当前上下文）；
- I_2 版本：同期优先（同期证据决定档位）、跨期仅负证据降半档（×0.75）、
  无来源旧行按同期处理（向后兼容）、无历史逐值等 I_0；
- I_1 行为不变（同数据仍按 ×0.5 降档）；
- I_2 走改进器版本台账（无探针拒、同号改摘要拒、可重建）；
- 世代编排器开代点读取当前策略来源并入账；I_2 投影刷新带当前上下文；
- 治理对账读面 attemptAttribution 带 policyContext/samePolicyContext；
- 生产装配 wireAgentRsi 的策略来源闭包随运行时模型切换实时读取。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from neurova.evolution.rsi.candidate_policy import (
    CROSS_CONTEXT_EVIDENCE_PENALTY,
    HISTORY_EVIDENCE_PENALTY,
    I_0_VERSION,
    I_2_SUMMARY,
    I_2_VERSION,
    CandidatePolicy,
    ImproverVersionLedger,
)
from neurova.evolution.rsi.gate_verdict import GateVerdict
from neurova.evolution.rsi.generation_ledger import (
    ChangeRef,
    EvolutionGeneration,
    GenerationLedger,
    normalizePolicyContext,
    samePolicyContext,
)
from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
from neurova.evolution.rsi.problem_ledger import ProblemLedger
from neurova.evolution.rsi.recursive_ratchet_pruner import Candidate
from neurova.evolution.rsi.shadow_verify import ShadowRunResult
from neurova.evolution.rsi.survival_probe import CRITERION_ORDER


def _deps():
    return dict(
        setpoint_lookup=lambda s, p: 1.0,
        performance_extractor=lambda signals: 0.5,
        sealed_validator=None,
    )


def _candidate(parameter="s.p", current=0.5, new=0.6):
    return Candidate(
        id=f"{parameter}.10",
        name="toward_10pct",
        parameters={"parameter": parameter, "new_value": new,
                    "adjustment_ratio": 0.10},
        complexity=0.1,
        heuristic_score=0.5,
        metadata={"optimization": {
            "system": "s", "parameter": parameter,
            "current_value": current, "new_value": new,
            "performance": 0.5, "setpoint": 1.0,
        }, "performance": 0.5},
    )


def _group(attempts, parameter="s.p", direction="up"):
    return {
        "ownerAgentId": "agent-a",
        "targetId": "rsi.parameterFamily",
        "parameter": parameter,
        "direction": direction,
        "attempts": attempts,
        "attemptCount": len(attempts),
        "hitCount": 0,
        "rollbackCount": 0,
        "lastOutcome": {},
        "lastStatus": "",
    }


def _attempt(no, *, status="rejected", same=None, context=None, observed=None):
    record = {
        "generationNo": no,
        "rationale": "尝试",
        "predictedTargets": [],
        "observedOutcome": dict(observed or {}),
        "verdict": {},
        "decision": None,
        "status": status,
        "policyContext": dict(context or {}),
    }
    if same is not None:
        record["samePolicyContext"] = same
    return record


def _gen(no, *, owner="agent-a", status="rejected", context=None,
         ref="p.threshold: 1 -> 2"):
    return EvolutionGeneration(
        generationNo=no,
        parentNo=None,
        basisCommit="abc1234",
        createdAt="2026-12-16T00:00:00+00:00",
        signals=[],
        changes=[
            ChangeRef(
                targetId="rsi.parameterFamily",
                kind="parameter",
                ref=ref,
                rationale="setpoint 梯度",
                predictedTargets=[],
                observedOutcome={},
            )
        ],
        verdicts={},
        decision=None,
        status=status,
        roundNo=no,
        ownerAgentId=owner,
        policyContext=dict(context or {}),
    )


class TestPolicyContextSchema:
    def test_normalizeKeepsKnownNonEmptyKeysOnly(self):
        assert normalizePolicyContext(
            {"provider": " p1 ", "model": " m1 ", "extra": "x"}
        ) == {"provider": "p1", "model": "m1"}
        assert normalizePolicyContext(None) == {}
        assert normalizePolicyContext({"provider": "", "model": "  "}) == {}

    def test_samePolicyContextIsThreeStateAndHonest(self):
        current = {"provider": "p1", "model": "m1"}
        assert samePolicyContext(current, dict(current)) is True
        assert samePolicyContext(current, {"provider": "p2", "model": "m1"}) is False
        assert samePolicyContext(current, {"provider": "p1", "model": "m2"}) is False
        assert samePolicyContext(current, {}) is None
        assert samePolicyContext({}, current) is None
        # 只有一侧已知的键不冒充同期：无法判定 → None
        assert samePolicyContext({"model": "m1"}, current) is None
        assert samePolicyContext({"provider": "p1"}, {"model": "m1"}) is None

    def test_openGenerationStampsPolicyContextAndPersistsVersion3(self, tmp_path):
        path = tmp_path / "gen.json"
        ledger = GenerationLedger(statePath=path)
        gen = ledger.openGeneration(
            None, [], [], "abc", ownerAgentId="agent-a",
            policyContext={"provider": "p1", "model": "m1", "junk": "x"},
        )
        assert gen.policyContext == {"provider": "p1", "model": "m1"}
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["version"] == 3
        reloaded = GenerationLedger(statePath=path).get(gen.generationNo)
        assert reloaded is not None
        assert reloaded.policyContext == {"provider": "p1", "model": "m1"}

    def test_v2PayloadWithoutPolicyContextLoadsAsUnknown(self, tmp_path):
        path = tmp_path / "v2.json"
        path.write_text(json.dumps({
            "version": 2,
            "generations": [
                {
                    "generationNo": 1,
                    "parentNo": None,
                    "basisCommit": "abc",
                    "createdAt": "2026-11-30T00:00:00+00:00",
                    "status": "proposed",
                    "ownerAgentId": "agent-a",
                    "signals": [],
                    "changes": [],
                    "verdicts": {},
                }
            ],
        }), encoding="utf-8")
        gen = GenerationLedger(statePath=path).get(1)
        assert gen is not None
        assert gen.policyContext == {}


class TestProblemLedgerProvenance:
    def test_attemptsCarryPolicyContextAndSameFlag(self):
        gens = [
            _gen(1, status="rejected", context={"provider": "p1", "model": "m1"}),
            _gen(2, status="rejected", context={"provider": "p1", "model": "m2"}),
        ]
        groups = ProblemLedger(
            gens,
            ownerAgentId="agent-a",
            currentPolicyContext={"provider": "p1", "model": "m2"},
        ).groupProblems()
        attempts = groups[0]["attempts"]
        assert [a["policyContext"] for a in attempts] == [
            {"provider": "p1", "model": "m1"},
            {"provider": "p1", "model": "m2"},
        ]
        assert [a["samePolicyContext"] for a in attempts] == [False, True]

    def test_withoutCurrentContextSameFlagIsUnknown(self):
        gens = [_gen(1, context={"provider": "p1", "model": "m1"})]
        groups = ProblemLedger(gens, ownerAgentId="agent-a").groupProblems()
        assert groups[0]["attempts"][0]["policyContext"] == {
            "provider": "p1", "model": "m1"
        }
        assert groups[0]["attempts"][0]["samePolicyContext"] is None

    def test_legacyRowsWithoutContextStayUnknown(self):
        gens = [_gen(1)]
        groups = ProblemLedger(
            gens, ownerAgentId="agent-a",
            currentPolicyContext={"provider": "p1", "model": "m1"},
        ).groupProblems()
        assert groups[0]["attempts"][0]["policyContext"] == {}
        assert groups[0]["attempts"][0]["samePolicyContext"] is None


class TestCandidatePolicyI2:
    def test_i2_equals_i0_without_history(self):
        c0 = _candidate()
        i0 = CandidatePolicy.I_0(**_deps())
        i2 = CandidatePolicy.I_2(problem_history=None, **_deps())
        assert i2.heuristicScore(c0) == i0.heuristicScore(c0)

    def test_same_context_negative_penalized_full(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[_attempt(1, status="rejected", same=True)]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(
            base * HISTORY_EVIDENCE_PENALTY
        )

    def test_cross_context_only_negative_discounted(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[_attempt(1, status="rejected", same=False)]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(
            base * CROSS_CONTEXT_EVIDENCE_PENALTY
        )

    def test_same_context_evidence_takes_priority_over_cross_negative(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[
                _attempt(1, status="deployed", same=True),
                _attempt(2, status="rejected", same=False),
            ]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(base)

    def test_legacy_unknown_same_flag_treated_as_same(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[_attempt(1, status="rejected", same=None)]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(
            base * HISTORY_EVIDENCE_PENALTY
        )

    def test_cross_negative_outside_window_not_counted(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[
                _attempt(1, status="rejected", same=False),
                _attempt(2, status="deployed", same=False),
                _attempt(3, status="deployed", same=False),
                _attempt(4, status="deployed", same=False),
            ]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(base)

    def test_full_chain_identical_without_projection(self):
        c0 = _candidate()
        i0 = CandidatePolicy.I_0(**_deps())
        i2 = CandidatePolicy.I_2(problem_history=[], **_deps())
        assert i2.heuristicScore(c0) == i0.heuristicScore(c0)
        assert i2.quickEvalScore(c0) == i0.quickEvalScore(c0)
        assert i2.validationResult(c0) == i0.validationResult(c0)

    def test_rolledback_recent_penalizes(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[
                _attempt(1, status="deployed", same=True),
                _attempt(2, status="rolledBack", same=True,
                         observed={"rolledBack": True}),
            ]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(
            base * HISTORY_EVIDENCE_PENALTY
        )

    def test_window_is_three_recent(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[
                _attempt(1, status="rejected", same=True),
                _attempt(2, status="deployed", same=True),
                _attempt(3, status="deployed", same=True),
                _attempt(4, status="deployed", same=True),
            ]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(base)

    def test_reverse_direction_not_penalized(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(direction="up", attempts=[
                _attempt(1, status="rejected", same=True)]),
        ], **_deps())
        cand = _candidate(current=0.9, new=0.8)
        assert i2.heuristicScore(cand) == pytest.approx(
            CandidatePolicy.I_0(**_deps()).heuristicScore(cand)
        )

    def test_different_parameter_not_penalized(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(parameter="other.p", attempts=[
                _attempt(1, status="rejected", same=True)]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(base)

    def test_all_green_deployed_restores_base(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[
                _attempt(1, status="deployed", same=True),
                _attempt(2, status="deployed", same=True),
            ]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(base)

    def test_mixed_evidence_penalizes(self):
        i2 = CandidatePolicy.I_2(problem_history=[
            _group(attempts=[
                _attempt(1, status="deployed", same=True),
                _attempt(2, status="rejected", same=True),
            ]),
        ], **_deps())
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert i2.heuristicScore(_candidate()) == pytest.approx(
            base * HISTORY_EVIDENCE_PENALTY
        )

    def test_i1_retired_from_candidate_policy(self):
        import neurova.evolution.rsi.candidate_policy as module

        assert not hasattr(module, "I_1_VERSION")
        assert not hasattr(module, "I_1_SUMMARY")
        assert not hasattr(CandidatePolicy, "I_1")

    def test_forged_version_rejected(self):
        ledger = ImproverVersionLedger()
        with pytest.raises(KeyError, match="未在台账注册"):
            ledger.requireKnown("I_9")

    def test_i2_goes_through_version_ledger_and_rebuilds(self, tmp_path):
        ledger = ImproverVersionLedger(path=tmp_path / "ledger.json")
        ledger.register(I_0_VERSION, "I_0 summary")
        ledger.register_upgraded_version(
            version=I_2_VERSION,
            summary=I_2_SUMMARY,
            derived_from=I_0_VERSION,
            derivation={"kind": "history_evidence_provenance", "window": 3},
            probe_readout={"state": "measured", "score": 0.1},
        )
        entry = ledger.latestUpgradedEntry()
        assert entry is not None and entry["version"] == I_2_VERSION
        rebuilt = CandidatePolicy.fromLedgerEntry(
            entry, _deps(), problem_history=[
                _group(attempts=[_attempt(1, status="rejected", same=False)]),
            ],
        )
        assert rebuilt.version == I_2_VERSION
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert rebuilt.heuristicScore(_candidate()) == pytest.approx(
            base * CROSS_CONTEXT_EVIDENCE_PENALTY
        )


class _StubShadowVerify:
    def verify(self, change) -> ShadowRunResult:
        verdicts = {
            name: GateVerdict.passed(f"{name} 通过（桩）") for name in CRITERION_ORDER
        }
        verdicts["parameterApply"] = GateVerdict.passed("参数应用通过（桩）")
        verdicts["g2Business"] = GateVerdict.passed("业务判据通过（桩）")
        verdicts["g3Regression"] = GateVerdict.passed("回归判据通过（桩）")
        return ShadowRunResult(
            changeId=change.changeId,
            kind=change.kind,
            verdicts=verdicts,
            overall="passed",
            durationMs=0,
            dataRoot="stub://data",
            workspace="stub://ws",
        )


class TestOrchestratorProvenanceWiring:
    def test_openGenerationReadsCurrentPolicyContext(self):
        rsi = SimpleNamespace(agent_id="agent-a")
        genOrch = GenerationOrchestrator(
            rsiOrchestrator=rsi,
            ledger=GenerationLedger(),
            shadowVerify=_StubShadowVerify(),
            policyContextProvider=lambda: {"provider": "p1", "model": "m1"},
        )
        optimization = {
            "system": "s", "parameter": "s.p",
            "current_value": 1, "new_value": 2,
            "reason": "r", "predicted_targets": [],
        }
        gen = genOrch._openAndShadow(1, {}, [optimization], "converged")
        assert gen.policyContext == {"provider": "p1", "model": "m1"}

    def test_refreshProblemHistoryFeedsCurrentContextToI2(self):
        policy = CandidatePolicy.I_2(problem_history=[], **_deps())
        rsi = SimpleNamespace(agent_id="agent-a", _candidate_policy=policy)
        ledger = GenerationLedger()
        gen = ledger.openGeneration(
            None, [],
            [ChangeRef(targetId="rsi.parameterFamily", kind="parameter",
                       ref="s.p: 0.5 -> 0.6")],
            "abc",
            ownerAgentId="agent-a",
            policyContext={"provider": "p1", "model": "m1"},
        )
        ledger.markRejected(gen.generationNo, "旧模型下拒绝")
        genOrch = GenerationOrchestrator(
            rsiOrchestrator=rsi,
            ledger=ledger,
            policyContextProvider=lambda: {"provider": "p1", "model": "m2"},
        )
        genOrch._refreshPolicyProblemHistory()
        base = CandidatePolicy.I_0(**_deps()).heuristicScore(_candidate())
        assert policy.heuristicScore(_candidate()) == pytest.approx(
            base * CROSS_CONTEXT_EVIDENCE_PENALTY
        )

    def test_attemptAttributionReadoutCarriesPolicyContext(self):
        from neurova.evolution.rsi.orchestrator import RSIOrchestrator

        ledger = GenerationLedger()
        gen = ledger.openGeneration(
            None, [],
            [ChangeRef(targetId="rsi.parameterFamily", kind="parameter",
                       ref="s.p: 0.5 -> 0.6")],
            "abc",
            ownerAgentId="agent-a",
            policyContext={"provider": "p1", "model": "m1"},
        )
        ledger.markRejected(gen.generationNo, "旧模型下拒绝")
        genOrch = GenerationOrchestrator(
            rsiOrchestrator=SimpleNamespace(agent_id="agent-a"),
            ledger=ledger,
            policyContextProvider=lambda: {"provider": "p1", "model": "m2"},
        )
        rsi = SimpleNamespace(
            agent_id="agent-a", generationOrchestrator=genOrch
        )
        out = RSIOrchestrator._attemptAttributionReadout(rsi)
        entry = out["buckets"]["agent-a"]["entries"][0]
        assert entry["policyContext"] == {"provider": "p1", "model": "m1"}
        assert entry["samePolicyContext"] is False
        assert out["currentPolicyContext"] == {"provider": "p1", "model": "m2"}


class TestCrossContextSwitchActivation:
    """默认开启：默认装配选 I_2；显式关闭维持 I_0（零行为差）。"""

    @staticmethod
    def _buildRsi(tmp_path, monkeypatch, *, enabled=None):
        from neurova.evolution.rsi.orchestrator import RSIOrchestrator
        from tests.unit.evolution.conftest import _default_systems

        settings_path = tmp_path / "evolution_settings.json"
        if enabled is None:
            monkeypatch.setenv(
                "NEUROVA_EVOLUTION_SETTINGS", str(tmp_path / "no_settings.json")
            )
        else:
            settings_path.write_text(
                json.dumps({"rsi_cross_context_evidence_enabled": enabled}),
                encoding="utf-8",
            )
            monkeypatch.setenv("NEUROVA_EVOLUTION_SETTINGS", str(settings_path))
        monkeypatch.setenv(
            "NEUROVA_RSI_IMPROVER_LEDGER", str(tmp_path / "improver_ledger.json")
        )
        gov_path = tmp_path / "governance_settings.json"
        gov_path.write_text("{}", encoding="utf-8")
        monkeypatch.setenv("NEUROVA_GOVERNANCE_SETTINGS", str(gov_path))
        systems = _default_systems(None)
        return RSIOrchestrator(
            sleep_system=systems["sleep"],
            emotion_system=systems["emotion"],
            experience_system=systems["experience"],
            tool_memory_system=systems["tool_memory"],
            agent_id="pc-switch",
        )

    def test_switch_defaults_on(self):
        from neurova.evolution.evolution_settings import EvolutionSettings

        assert EvolutionSettings().rsi_cross_context_evidence_enabled is True

    def test_default_assembly_selects_i2(self, tmp_path, monkeypatch):
        orch = self._buildRsi(tmp_path, monkeypatch, enabled=None)
        assert orch._candidate_policy.version == I_2_VERSION

    def test_switch_on_selects_i2_at_assembly(self, tmp_path, monkeypatch):
        orch = self._buildRsi(tmp_path, monkeypatch, enabled=True)
        assert orch._candidate_policy.version == I_2_VERSION

    def test_switch_off_keeps_i0(self, tmp_path, monkeypatch):
        orch = self._buildRsi(tmp_path, monkeypatch, enabled=False)
        assert orch._candidate_policy.version == I_0_VERSION

    def test_assembly_does_not_register_retired_i1(self, tmp_path, monkeypatch):
        from neurova.evolution.rsi.candidate_policy import resolve_improver_ledger

        self._buildRsi(tmp_path, monkeypatch, enabled=True)
        versions = [e["version"] for e in resolve_improver_ledger().readAll()]
        assert "I_1" not in versions
        assert I_2_VERSION in versions

    def test_switch_bool_coerced_on_update(self, tmp_path, monkeypatch):
        from neurova.evolution.evolution_settings import update_settings

        monkeypatch.setenv(
            "NEUROVA_EVOLUTION_SETTINGS", str(tmp_path / "evolution_settings.json")
        )
        updated = update_settings(rsi_cross_context_evidence_enabled=1)
        assert updated.rsi_cross_context_evidence_enabled is True

    def test_settings_patch_exposes_switch(self):
        from neurova.api.endpoints.text_evolution_api import SettingsPatch

        assert "rsi_cross_context_evidence_enabled" in SettingsPatch.model_fields


class TestAgentWiringPolicyContext:
    def test_wireAgentRsiReadsLiveModelSwitch(self, monkeypatch):
        from neurova.evolution.rsi.agent_wiring import wireAgentRsi
        from tests.unit.evolution.conftest import _default_systems

        monkeypatch.delenv("NEUROVA_EVOLUTION_GENERATIONS", raising=False)
        systems = _default_systems(None)
        agent = SimpleNamespace(
            config=SimpleNamespace(
                name="pc-wire", agent_id="pc-wire",
                llm_provider="p1",
                llm_config=SimpleNamespace(model="m1"),
            ),
            llm_client=SimpleNamespace(model="m1", provider_id="p1"),
            memory_manager=SimpleNamespace(_emotion_module=systems["emotion"]),
            sleep_consolidation=systems["sleep"],
            evolution=SimpleNamespace(experience_feedback=systems["experience"]),
            tool_memory=systems["tool_memory"],
            temperature_engine=None,
        )
        wireAgentRsi(agent)
        genOrch = agent.rsi_orchestrator.generationOrchestrator
        assert genOrch is not None
        assert genOrch.currentPolicyContext() == {"provider": "p1", "model": "m1"}
        agent.llm_client = SimpleNamespace(model="m2", provider_id="p1")
        assert genOrch.currentPolicyContext() == {"provider": "p1", "model": "m2"}
