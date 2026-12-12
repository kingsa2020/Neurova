# -*- coding: utf-8 -*-
"""E1 窄化重试门——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 E1）：
- 开关关（默认）→ 零行为差（门禁不过直接拒绝，逐值同旧版）；
- G0 存活失败不重试（结构问题不是幅度问题）；
- G2 业务/G3 回归失败且开关开 → 窄化一次（new = current + (new−current)/2）
  重走全量影子验证+门禁链；
- 窄化过门 → 以窄化值落判据与裁决，ChangeRef.ref 注记「窄化重试通过」；
- 窄化再败 → 原样拒绝留档；
- 每轮至多一次重试；两轮判据都留账（首轮判据键加后缀 .preNarrow）；
- 窄化只对参数族（文本候选不适用）。
"""

from types import SimpleNamespace

import pytest

from neurova.evolution.rsi.gate_verdict import GateVerdict


def _patchSettings(monkeypatch, *, narrowRetry: bool):
    monkeypatch.setattr(
        "neurova.evolution.evolution_settings.load_settings",
        lambda: SimpleNamespace(rsi_narrow_retry_enabled=narrowRetry),
    )


class TestSwitchOffZeroDiff:
    def test_switch_off_default_no_retry(self, monkeypatch):
        """开关默认关：G2 失败直接拒绝，不触发重试。"""
        from neurova.evolution.rsi import generation_orchestrator as mod

        _patchSettings(monkeypatch, narrowRetry=False)
        calls = []

        class _FakeLedger:
            def openGeneration(self, **kw):
                if not hasattr(self, "_stored"):
                    self._stored = {}
                g = SimpleNamespace(
                    generationNo=1, changes=kw["changes"], verdicts={},
                    status="shadowTesting")
                self._stored[1] = g
                return g

            def recordVerdicts(self, *a, **kw):
                pass

            def currentBaseline(self):
                return None

            def get(self, genNo):
                stored = getattr(self, "_stored", {}).get(genNo)
                if stored is not None:
                    return stored
                return SimpleNamespace(
                    generationNo=genNo, changes=[], verdicts={})

            def markRejected(self, genNo, reason):
                calls.append(("rejected", reason))

        class _FakeShadow:
            def verify(self, change):
                return SimpleNamespace(
                    verdicts={"g2Business": GateVerdict.failed("业务不过"),
                              "overall": GateVerdict.failed("业务不过")},
                    overall="failed")

        pipe = mod.GenerationOrchestrator.__new__(mod.GenerationOrchestrator)
        pipe._roundGenerations = {}
        pipe._roundChanges = {}
        pipe._roundShadow = {}
        pipe._shadowConcurrencyPeak = {}
        pipe._shadowRunTelemetry = {}
        pipe._narrowRetryRounds = set()
        pipe._ledger = _FakeLedger()
        pipe._shadow = lambda: _FakeShadow()
        pipe._ownerAgentId = lambda: "agent-a"
        pipe._cleanupShadowRoots = lambda roundNo: None
        pipe._decisionKindFor = lambda roundNo: "manual"

        gen = pipe._openAndShadow(1, {}, [{
            "system": "s", "parameter": "s.p", "current_value": 0.5,
            "new_value": 0.6, "predicted_targets": ["s.p"],
        }], "")
        assert calls and calls[0][0] == "rejected"
        assert 1 not in pipe._narrowRetryRounds  # 未触发重试

    def test_switch_off_g3_also_no_retry(self, monkeypatch):
        """G3 回归失败同样不重试（开关关）。"""
        from neurova.evolution.rsi import generation_orchestrator as mod

        _patchSettings(monkeypatch, narrowRetry=False)
        rejected = []

        class _FakeLedger:
            def openGeneration(self, **kw):
                if not hasattr(self, "_stored"):
                    self._stored = {}
                g = SimpleNamespace(
                    generationNo=1, changes=kw["changes"], verdicts={},
                    status="shadowTesting")
                self._stored[1] = g
                return g

            def recordVerdicts(self, *a, **kw):
                pass

            def currentBaseline(self):
                return None

            def get(self, genNo):
                stored = getattr(self, "_stored", {}).get(genNo)
                if stored is not None:
                    return stored
                return SimpleNamespace(
                    generationNo=genNo, changes=[], verdicts={})

            def markRejected(self, genNo, reason):
                rejected.append(reason)

        class _FakeShadow:
            def verify(self, change):
                return SimpleNamespace(
                    verdicts={"g3Regression": GateVerdict.failed("回归不过"),
                              "overall": GateVerdict.failed("回归不过")},
                    overall="failed")

        pipe = mod.GenerationOrchestrator.__new__(mod.GenerationOrchestrator)
        pipe._roundGenerations = {}
        pipe._roundChanges = {}
        pipe._roundShadow = {}
        pipe._shadowConcurrencyPeak = {}
        pipe._shadowRunTelemetry = {}
        pipe._narrowRetryRounds = set()
        pipe._ledger = _FakeLedger()
        pipe._shadow = lambda: _FakeShadow()
        pipe._ownerAgentId = lambda: "agent-a"
        pipe._cleanupShadowRoots = lambda roundNo: None
        pipe._decisionKindFor = lambda roundNo: "manual"

        pipe._openAndShadow(1, {}, [{
            "system": "s", "parameter": "s.p", "current_value": 0.5,
            "new_value": 0.6, "predicted_targets": ["s.p"],
        }], "")
        assert rejected  # 直接拒绝，无重试


class TestG0NoRetry:
    def test_g0_failure_never_retries(self, monkeypatch):
        """G0 存活失败不重试——结构问题不是幅度问题。"""
        from neurova.evolution.rsi import generation_orchestrator as mod

        _patchSettings(monkeypatch, narrowRetry=True)
        verifyCalls = []

        class _FakeLedger:
            def openGeneration(self, **kw):
                if not hasattr(self, "_stored"):
                    self._stored = {}
                g = SimpleNamespace(
                    generationNo=1, changes=kw["changes"], verdicts={},
                    status="shadowTesting")
                self._stored[1] = g
                return g

            def recordVerdicts(self, *a, **kw):
                pass

            def currentBaseline(self):
                return None

            def get(self, genNo):
                stored = getattr(self, "_stored", {}).get(genNo)
                if stored is not None:
                    return stored
                return SimpleNamespace(
                    generationNo=genNo, changes=[], verdicts={})

            def markRejected(self, genNo, reason):
                pass

        class _FakeShadow:
            def verify(self, change):
                verifyCalls.append(change)
                return SimpleNamespace(
                    verdicts={"g0": GateVerdict.failed("存活塌方"),
                              "overall": GateVerdict.failed("存活塌方")},
                    overall="failed")

        pipe = mod.GenerationOrchestrator.__new__(mod.GenerationOrchestrator)
        pipe._roundGenerations = {}
        pipe._roundChanges = {}
        pipe._roundShadow = {}
        pipe._shadowConcurrencyPeak = {}
        pipe._shadowRunTelemetry = {}
        pipe._narrowRetryRounds = set()
        pipe._ledger = _FakeLedger()
        pipe._shadow = lambda: _FakeShadow()
        pipe._ownerAgentId = lambda: "agent-a"
        pipe._cleanupShadowRoots = lambda roundNo: None
        pipe._decisionKindFor = lambda roundNo: "manual"

        pipe._openAndShadow(1, {}, [{
            "system": "s", "parameter": "s.p", "current_value": 0.5,
            "new_value": 0.6, "predicted_targets": ["s.p"],
        }], "")
        assert len(verifyCalls) == 1  # 只验证一次，无窄化重试


class TestNarrowRetryPasses:
    def test_g2_failure_narrows_and_passes(self, monkeypatch):
        """G2 失败 + 开关开 → 窄化一次重验过门 → 以窄化值落账。"""
        from neurova.evolution.rsi import generation_orchestrator as mod

        _patchSettings(monkeypatch, narrowRetry=True)
        verifyCalls = []
        chainCalls = []

        class _FakeLedger:
            def openGeneration(self, **kw):
                if not hasattr(self, "_stored"):
                    self._stored = {}
                g = SimpleNamespace(
                    generationNo=1, changes=kw["changes"], verdicts={},
                    status="shadowTesting")
                self._stored[1] = g
                return g

            def recordVerdicts(self, genNo, verdicts):
                chainCalls.append(dict(verdicts))

            def currentBaseline(self):
                return None

            def get(self, genNo):
                stored = getattr(self, "_stored", {}).get(genNo)
                if stored is not None:
                    return stored
                return SimpleNamespace(
                    generationNo=genNo, changes=[], verdicts={})

            def markRejected(self, genNo, reason):
                raise AssertionError("窄化过门不应拒绝")

        first = SimpleNamespace(
            verdicts={"build": GateVerdict.passed("存活"),
                      "g2Business": GateVerdict.failed("业务不过"),
                      "overall": GateVerdict.failed("业务不过")},
            overall="failed")
        second = SimpleNamespace(
            verdicts={"build": GateVerdict.passed("存活"),
                      "g2Business": GateVerdict.passed("窄化后过"),
                      "overall": GateVerdict.passed("窄化后过")},
            overall="passed")

        class _FakeShadow:
            def verify(self, change):
                verifyCalls.append(dict(change.parameterOverrides))
                return first if len(verifyCalls) == 1 else second

        pipe = mod.GenerationOrchestrator.__new__(mod.GenerationOrchestrator)
        pipe._roundGenerations = {}
        pipe._roundChanges = {}
        pipe._roundShadow = {}
        pipe._shadowConcurrencyPeak = {}
        pipe._shadowRunTelemetry = {}
        pipe._narrowRetryRounds = set()
        pipe._ledger = _FakeLedger()
        pipe._shadow = lambda: _FakeShadow()
        pipe._ownerAgentId = lambda: "agent-a"
        pipe._cleanupShadowRoots = lambda roundNo: None
        pipe._decisionKindFor = lambda roundNo: "manual"

        gen = pipe._openAndShadow(1, {}, [{
            "system": "s", "parameter": "s.p", "current_value": 0.5,
            "new_value": 0.7, "predicted_targets": ["s.p"],
        }], "")
        # 窄化值代数：new = current + (new−current)/2 = 0.5 + 0.1 = 0.6
        assert verifyCalls[0] == {"s": {"p": 0.7}}
        assert verifyCalls[1] == {"s": {"p": 0.6}}
        # 窄化注记进 ref
        ref = gen.changes[0].ref
        assert "窄化" in ref and "0.7" in ref

    def test_g3_failure_narrows(self, monkeypatch):
        """G3 回归失败同样触发窄化重试。"""
        from neurova.evolution.rsi import generation_orchestrator as mod

        _patchSettings(monkeypatch, narrowRetry=True)
        verifyCalls = []

        class _FakeLedger:
            def openGeneration(self, **kw):
                if not hasattr(self, "_stored"):
                    self._stored = {}
                g = SimpleNamespace(
                    generationNo=1, changes=kw["changes"], verdicts={},
                    status="shadowTesting")
                self._stored[1] = g
                return g

            def recordVerdicts(self, *a, **kw):
                pass

            def currentBaseline(self):
                return None

            def get(self, genNo):
                stored = getattr(self, "_stored", {}).get(genNo)
                if stored is not None:
                    return stored
                return SimpleNamespace(
                    generationNo=genNo, changes=[], verdicts={})

            def markRejected(self, genNo, reason):
                pass

        first = SimpleNamespace(
            verdicts={"build": GateVerdict.passed("存活"),
                      "g3Regression": GateVerdict.failed("回归不过"),
                      "overall": GateVerdict.failed("回归不过")},
            overall="failed")
        second = SimpleNamespace(
            verdicts={"build": GateVerdict.passed("存活"),
                      "g3Regression": GateVerdict.passed("窄化后过"),
                      "overall": GateVerdict.passed("窄化后过")},
            overall="passed")

        class _FakeShadow:
            def verify(self, change):
                verifyCalls.append(dict(change.parameterOverrides))
                return first if len(verifyCalls) == 1 else second

        pipe = mod.GenerationOrchestrator.__new__(mod.GenerationOrchestrator)
        pipe._roundGenerations = {}
        pipe._roundChanges = {}
        pipe._roundShadow = {}
        pipe._shadowConcurrencyPeak = {}
        pipe._shadowRunTelemetry = {}
        pipe._narrowRetryRounds = set()
        pipe._ledger = _FakeLedger()
        pipe._shadow = lambda: _FakeShadow()
        pipe._ownerAgentId = lambda: "agent-a"
        pipe._cleanupShadowRoots = lambda roundNo: None
        pipe._decisionKindFor = lambda roundNo: "manual"

        pipe._openAndShadow(1, {}, [{
            "system": "s", "parameter": "s.p", "current_value": 0.5,
            "new_value": 0.9, "predicted_targets": ["s.p"],
        }], "")
        assert len(verifyCalls) == 2
        assert verifyCalls[1] == {"s": {"p": 0.7}}  # 0.5+(0.9-0.5)/2


class TestNarrowRetryFailsAgain:
    def test_narrowed_retry_fails_rejected_as_is(self, monkeypatch):
        """窄化再败 → 原样拒绝留档（不无限重试）。"""
        from neurova.evolution.rsi import generation_orchestrator as mod

        _patchSettings(monkeypatch, narrowRetry=True)
        verifyCalls = []
        rejected = []

        class _FakeLedger:
            def openGeneration(self, **kw):
                if not hasattr(self, "_stored"):
                    self._stored = {}
                g = SimpleNamespace(
                    generationNo=1, changes=kw["changes"], verdicts={},
                    status="shadowTesting")
                self._stored[1] = g
                return g

            def recordVerdicts(self, *a, **kw):
                pass

            def currentBaseline(self):
                return None

            def get(self, genNo):
                stored = getattr(self, "_stored", {}).get(genNo)
                if stored is not None:
                    return stored
                return SimpleNamespace(
                    generationNo=genNo, changes=[], verdicts={})

            def markRejected(self, genNo, reason):
                rejected.append(reason)

        failed = SimpleNamespace(
            verdicts={"build": GateVerdict.passed("存活"),
                      "g2Business": GateVerdict.failed("业务不过"),
                      "overall": GateVerdict.failed("业务不过")},
            overall="failed")

        class _FakeShadow:
            def verify(self, change):
                verifyCalls.append(change)
                return failed  # 两轮都败

        pipe = mod.GenerationOrchestrator.__new__(mod.GenerationOrchestrator)
        pipe._roundGenerations = {}
        pipe._roundChanges = {}
        pipe._roundShadow = {}
        pipe._shadowConcurrencyPeak = {}
        pipe._shadowRunTelemetry = {}
        pipe._narrowRetryRounds = set()
        pipe._ledger = _FakeLedger()
        pipe._shadow = lambda: _FakeShadow()
        pipe._ownerAgentId = lambda: "agent-a"
        pipe._cleanupShadowRoots = lambda roundNo: None
        pipe._decisionKindFor = lambda roundNo: "manual"

        pipe._openAndShadow(1, {}, [{
            "system": "s", "parameter": "s.p", "current_value": 0.5,
            "new_value": 0.7, "predicted_targets": ["s.p"],
        }], "")
        assert len(verifyCalls) == 2  # 至多一次重试
        assert rejected  # 原样拒绝


class TestBothRoundsAccounted:
    def test_first_round_verdicts_kept_with_suffix(self, monkeypatch):
        """两轮判据都留账：首轮判据键加后缀 .preNarrow。"""
        from neurova.evolution.rsi import generation_orchestrator as mod

        _patchSettings(monkeypatch, narrowRetry=True)
        chainCalls = []

        class _FakeLedger:
            def openGeneration(self, **kw):
                if not hasattr(self, "_stored"):
                    self._stored = {}
                g = SimpleNamespace(
                    generationNo=1, changes=kw["changes"], verdicts={},
                    status="shadowTesting")
                self._stored[1] = g
                return g

            def recordVerdicts(self, genNo, verdicts):
                chainCalls.append((genNo, dict(verdicts)))

            def currentBaseline(self):
                return None

            def get(self, genNo):
                stored = getattr(self, "_stored", {}).get(genNo)
                if stored is not None:
                    return stored
                return SimpleNamespace(
                    generationNo=genNo, changes=[], verdicts={})

            def markRejected(self, genNo, reason):
                pass

        first = SimpleNamespace(
            verdicts={"build": GateVerdict.passed("存活"),
                      "g2Business": GateVerdict.failed("业务不过"),
                      "overall": GateVerdict.failed("业务不过")},
            overall="failed")
        second = SimpleNamespace(
            verdicts={"build": GateVerdict.passed("存活"),
                      "g2Business": GateVerdict.passed("窄化后过"),
                      "overall": GateVerdict.passed("窄化后过")},
            overall="passed")

        class _FakeShadow:
            def verify(self, change):
                return first if len(chainCalls) == 0 else second

        pipe = mod.GenerationOrchestrator.__new__(mod.GenerationOrchestrator)
        pipe._roundGenerations = {}
        pipe._roundChanges = {}
        pipe._roundShadow = {}
        pipe._shadowConcurrencyPeak = {}
        pipe._shadowRunTelemetry = {}
        pipe._narrowRetryRounds = set()
        pipe._ledger = _FakeLedger()
        pipe._shadow = lambda: _FakeShadow()
        pipe._ownerAgentId = lambda: "agent-a"
        pipe._cleanupShadowRoots = lambda roundNo: None
        pipe._decisionKindFor = lambda roundNo: "manual"

        pipe._openAndShadow(1, {}, [{
            "system": "s", "parameter": "s.p", "current_value": 0.5,
            "new_value": 0.7, "predicted_targets": ["s.p"],
        }], "")
        # 首轮判据带 .preNarrow 后缀（留档可归因）
        firstRound = chainCalls[0][1]
        assert any(k.endswith(".preNarrow") for k in firstRound), firstRound
        # 第二轮判据原键（最终判据）
        finalRound = chainCalls[-1][1]
        assert "g2" in finalRound and not any(
            k.endswith(".preNarrow") for k in finalRound)


class TestNarrowAlgebra:
    def test_narrow_value_algebra(self):
        """窄化值代数：new = current + (new−current)/2（向现值退半步）。"""
        from neurova.evolution.rsi.generation_orchestrator import (
            GenerationOrchestrator,
        )

        narrow = EvolutionOrchestratorNarrow = GenerationOrchestrator.narrowCandidateValue
        assert narrow(0.5, 0.7) == pytest.approx(0.6)
        assert narrow(0.5, 0.5) == pytest.approx(0.5)  # 同值不动
        assert narrow(2, 4) == pytest.approx(3)  # 整数族保真
        assert narrow(0.5, "x") is None  # 非数值诚实 None