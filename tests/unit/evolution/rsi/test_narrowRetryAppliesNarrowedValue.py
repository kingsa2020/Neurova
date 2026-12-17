"""A8：RSI 窄化重试过门后，实际应用值必须是窄化值；changeId 精确匹配。

根因：
- `_openAndShadowNarrowRetry` 用窄化值做完影子验证与门禁后，只给
  `gen.changes[].ref` 加注记，后续 `apply_optimizations` 仍消费原始全幅
  `optimizations`（原 new_value）→ 账本写「窄化通过」实际却落全幅值；
- 注记匹配用 `ref.startswith(parameter)` 前缀，`s.a` 会命中 `s.a.b` 的
  change（参数名前缀重叠时改错项）。
"""

from types import SimpleNamespace

import pytest

from neurova.evolution.rsi.gate_verdict import GateVerdict


def _patchSettings(monkeypatch, *, narrowRetry: bool = True):
    monkeypatch.setattr(
        "neurova.evolution.evolution_settings.load_settings",
        lambda: SimpleNamespace(rsi_narrow_retry_enabled=narrowRetry),
    )


def _makePipe(monkeypatch, verifyResults):
    from neurova.evolution.rsi import generation_orchestrator as mod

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
            return SimpleNamespace(generationNo=genNo, changes=[], verdicts={})

        def markRejected(self, genNo, reason):
            pass

    class _FakeShadow:
        def verify(self, change):
            idx = min(len(calls), len(verifyResults) - 1)
            calls.append(dict(change.parameterOverrides))
            return verifyResults[idx]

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
    return pipe, calls


def _firstFailSecondPass():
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
    return first, second


def testNarrowRetryPassWritesNarrowedValueBackToOptimizations(monkeypatch):
    _patchSettings(monkeypatch)
    first, second = _firstFailSecondPass()
    pipe, verifyCalls = _makePipe(monkeypatch, [first, second])
    opt = {
        "system": "s", "parameter": "s.p", "current_value": 0.5,
        "new_value": 0.7, "predicted_targets": ["s.p"],
    }

    gen = pipe._openAndShadow(1, {}, [opt], "")

    assert verifyCalls[1] == {"s": {"p": 0.6}}
    assert opt["new_value"] == pytest.approx(0.6), (
        "窄化过门后 optimizations 的 new_value 仍是原全幅值——后续应用会落错值"
    )
    ref = gen.changes[0].ref
    assert "窄化重试通过" in ref
    assert "0.7" in ref and "0.6" in ref, f"注记未同时记录原值与窄化值: {ref}"


def testNarrowRetryExactChangeIdBindingWithPrefixOverlap(monkeypatch):
    """s.a 不得前缀命中 s.a.b 的账本项：两项都必须各自收到注记与窄化值。"""
    _patchSettings(monkeypatch)
    first, second = _firstFailSecondPass()
    pipe, verifyCalls = _makePipe(
        monkeypatch, [first, first, second, second])
    opts = [
        {"system": "s", "parameter": "s.a.b", "current_value": 0.5,
         "new_value": 0.9, "predicted_targets": ["s.a.b"]},
        {"system": "s", "parameter": "s.a", "current_value": 0.5,
         "new_value": 0.7, "predicted_targets": ["s.a"]},
    ]

    gen = pipe._openAndShadow(1, {}, opts, "")

    assert verifyCalls[2] == {"s": {"a.b": 0.7}}
    assert verifyCalls[3] == {"s": {"a": 0.6}}
    assert opts[0]["new_value"] == pytest.approx(0.7)
    assert opts[1]["new_value"] == pytest.approx(0.6)
    assert all("窄化重试通过" in change.ref for change in gen.changes), (
        f"前缀匹配改错账本项: {[c.ref for c in gen.changes]}"
    )
    assert "0.7" in gen.changes[0].ref and "0.6" in gen.changes[1].ref


def testNarrowRetryFailLeavesOriginalValueUntouched(monkeypatch):
    _patchSettings(monkeypatch)
    first, _ = _firstFailSecondPass()
    failed = SimpleNamespace(
        verdicts={"build": GateVerdict.passed("存活"),
                  "g2Business": GateVerdict.failed("仍不过"),
                  "overall": GateVerdict.failed("仍不过")},
        overall="failed")
    pipe, verifyCalls = _makePipe(monkeypatch, [first, failed])
    opt = {
        "system": "s", "parameter": "s.p", "current_value": 0.5,
        "new_value": 0.7, "predicted_targets": ["s.p"],
    }

    gen = pipe._openAndShadow(1, {}, [opt], "")

    assert len(verifyCalls) == 2
    assert opt["new_value"] == 0.7
    assert "窄化重试通过" not in gen.changes[0].ref


def testRoundProposalsSyncToNarrowedValuesForManualApproval():
    from neurova.evolution.rsi.orchestrator import RSIOrchestrator

    org = RSIOrchestrator.__new__(RSIOrchestrator)
    org._iteration_count = 0
    org.deployment_controller = SimpleNamespace(get_current_phase=lambda: "phase-1")
    opt = {
        "system": "s", "parameter": "s.p", "current_value": 0.5,
        "new_value": 0.7, "predicted_targets": ["s.p"],
    }
    org._recordRoundProposals([opt])
    assert org._last_round_proposals["optimizations"][0]["new_value"] == 0.7

    opt["new_value"] = 0.6
    org._syncRoundProposalsFromOptimizations([opt])

    assert org._last_round_proposals["optimizations"][0]["new_value"] == 0.6, (
        "人工批准通道仍读到原全幅值"
    )
