# -*- coding: utf-8 -*-
"""A1 预测落账与代内归属——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 A1）：
- ``ChangeRef.predictedTargets`` / ``ChangeRef.observedOutcome`` 可选字段；
- ``EvolutionGeneration.ownerAgentId`` 代内归属（租户隔离前置）；
- 旧 payload（v1，无新键）读回缺键缺省不炸；
- ``annotateAttemptOutcome`` 注记：任何状态可注、幂等最后写胜、未知键拒绝；
- 世代编排器从所挂 RSI 编排器取归属落账、预测面透传；
- legacy 显式导入通道（A0 偏离补齐）：默认关、开则导入并 stamp 归属、
  损坏 fail-closed 不导入。
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from neurova.evolution.rsi.generation_ledger import (
    GenerationLedger,
    resolveGenerationsPersistencePath,
)


def _patchSettings(monkeypatch, tmp_path, *, legacyImport: bool) -> None:
    monkeypatch.delenv("NEUROVA_EVOLUTION_GENERATIONS", raising=False)
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        "neurova.evolution.evolution_settings.load_settings",
        lambda: SimpleNamespace(
            rsi_rollback_persistence_enabled=True,
            rsi_generations_legacy_import_enabled=legacyImport,
        ),
    )


def _changeDict(targetId="t1", ref="p: 1 -> 2"):
    return {"targetId": targetId, "kind": "parameter", "ref": ref,
            "rationale": "setpoint 梯度"}


def _writeLedgerFile(path: Path, generations, version=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": version, "generations": generations},
                   ensure_ascii=False),
        encoding="utf-8",
    )


def _v1GenerationDict(no=1):
    return {
        "generationNo": no,
        "parentNo": None,
        "basisCommit": "legacy",
        "createdAt": "2026-11-30T00:00:00+00:00",
        "signals": [],
        "changes": [_changeDict()],
        "verdicts": {},
        "decision": None,
        "deployment": None,
        "status": "rejected",
        "roundNo": 1,
    }


class TestChangeRefNewFields:
    def test_defaultsEmpty(self):
        from neurova.evolution.rsi.generation_ledger import ChangeRef

        change = ChangeRef(targetId="t1")
        assert change.predictedTargets == []
        assert change.observedOutcome == {}

    def test_roundTripCarriesNewFields(self, tmp_path):
        from neurova.evolution.rsi.generation_ledger import ChangeRef

        raw = ChangeRef(
            targetId="t1", kind="parameter", ref="p: 1 -> 2", rationale="r",
            predictedTargets=["s.p"],
            observedOutcome={"gain": 0.1, "hitRate": None},
        ).to_dict()
        back = ChangeRef.from_dict(raw)
        assert back.predictedTargets == ["s.p"]
        assert back.observedOutcome == {"gain": 0.1, "hitRate": None}

    def test_fromDictMissingKeysDefaults(self):
        from neurova.evolution.rsi.generation_ledger import ChangeRef

        back = ChangeRef.from_dict(_changeDict())
        assert back.predictedTargets == []
        assert back.observedOutcome == {}


class TestOwnershipStamping:
    def test_openGenerationStampsOwnerAndPersists(self, monkeypatch, tmp_path):
        _patchSettings(monkeypatch, tmp_path, legacyImport=False)
        path = resolveGenerationsPersistencePath(agentId="agA")
        ledger = GenerationLedger(statePath=path)
        gen = ledger.openGeneration(parentNo=None, signals=[], changes=[_changeDict()],
                                    basisCommit="x", ownerAgentId="agA")
        assert gen.ownerAgentId == "agA"
        reload = GenerationLedger(statePath=path)
        gens = reload.listAll()
        assert [g.ownerAgentId for g in gens] == ["agA"]
        assert '"ownerAgentId": "agA"' in path.read_text(encoding="utf-8")

    def test_twoAgentsOwnershipNeverMixes(self, monkeypatch, tmp_path):
        _patchSettings(monkeypatch, tmp_path, legacyImport=False)
        pathA = resolveGenerationsPersistencePath(agentId="agA")
        pathB = resolveGenerationsPersistencePath(agentId="agB")
        for path, owner in ((pathA, "agA"), (pathB, "agB")):
            GenerationLedger(statePath=path).openGeneration(
                parentNo=None, signals=[], changes=[_changeDict()],
                basisCommit="x", ownerAgentId=owner)
        gensA = GenerationLedger(statePath=pathA).listAll()
        gensB = GenerationLedger(statePath=pathB).listAll()
        assert all(g.ownerAgentId == "agA" for g in gensA)
        assert all(g.ownerAgentId == "agB" for g in gensB)
        assert not any(g.ownerAgentId == "agB" for g in gensA)

    def test_oldV1PayloadReadbackDefaults(self, monkeypatch, tmp_path):
        _patchSettings(monkeypatch, tmp_path, legacyImport=False)
        path = resolveGenerationsPersistencePath(agentId="agA")
        _writeLedgerFile(path, [_v1GenerationDict(1), _v1GenerationDict(2)], version=1)
        gens = GenerationLedger(statePath=path).listAll()
        assert [g.generationNo for g in gens] == [1, 2]
        assert all(g.ownerAgentId == "" for g in gens)
        assert all(c.predictedTargets == [] for g in gens for c in g.changes)
        assert all(c.observedOutcome == {} for g in gens for c in g.changes)

    def test_generationOrchestratorStampsFromRsi(self, monkeypatch, tmp_path):
        from neurova.evolution.rsi.generation_orchestrator import (
            GenerationOrchestrator,
        )
        from neurova.evolution.rsi.shadow_verify import ShadowRunResult

        _patchSettings(monkeypatch, tmp_path, legacyImport=False)
        path = resolveGenerationsPersistencePath(agentId="agX")
        genOrch = GenerationOrchestrator(
            rsiOrchestrator=SimpleNamespace(agent_id="agX"),
            ledger=GenerationLedger(statePath=path),
        )
        monkeypatch.setattr(
            genOrch, "_verifyChange",
            lambda gen, change: ShadowRunResult(
                changeId=change.changeId, kind=change.kind, verdicts={},
                overall="unevidenced", durationMs=1,
                dataRoot="d", workspace="w"),
        )
        gen = genOrch.onRoundProposals(
            roundNo=1, feedbackSignals={}, convergenceStatus="stabilizing",
            optimizations=[{
                "system": "s", "parameter": "s.p", "current_value": 1.0,
                "new_value": 2.0, "reason": "toward setpoint",
                "predicted_targets": ["s.p"],
            }],
        )
        assert gen is not None
        assert gen.ownerAgentId == "agX"
        assert gen.changes[0].predictedTargets == ["s.p"]

    def test_generationOrchestratorWithoutRsiStampsEmpty(self, monkeypatch, tmp_path):
        from neurova.evolution.rsi.generation_orchestrator import (
            GenerationOrchestrator,
        )
        from neurova.evolution.rsi.shadow_verify import ShadowRunResult

        _patchSettings(monkeypatch, tmp_path, legacyImport=False)
        genOrch = GenerationOrchestrator(
            ledger=GenerationLedger(statePath=tmp_path / "g.json"),
        )
        monkeypatch.setattr(
            genOrch, "_verifyChange",
            lambda gen, change: ShadowRunResult(
                changeId=change.changeId, kind=change.kind, verdicts={},
                overall="unevidenced", durationMs=1,
                dataRoot="d", workspace="w"),
        )
        gen = genOrch.onRoundProposals(
            roundNo=1, feedbackSignals={}, convergenceStatus="",
            optimizations=[{"system": "s", "parameter": "s.p",
                            "current_value": 1.0, "new_value": 2.0,
                            "reason": "r", "predicted_targets": ["s.p"]}],
        )
        assert gen is not None
        assert gen.ownerAgentId == ""

    def test_changeRefForMapsPredictedTargets(self, tmp_path):
        from neurova.evolution.rsi.generation_orchestrator import (
            GenerationOrchestrator,
        )

        genOrch = GenerationOrchestrator()
        change = genOrch._changeRefFor({
            "parameter": "s.p", "current_value": 1, "new_value": 2,
            "reason": "r", "predicted_targets": ["s.p"],
        })
        assert change.predictedTargets == ["s.p"]
        without = genOrch._changeRefFor({
            "parameter": "s.p", "current_value": 1, "new_value": 2,
            "reason": "r",
        })
        assert without.predictedTargets == []


class TestAnnotateAttemptOutcome:
    def _ledgerWithOneChange(self, tmp_path):
        path = tmp_path / "ledger.json"
        ledger = GenerationLedger(statePath=path)
        gen = ledger.openGeneration(parentNo=None, signals=[],
                                    changes=[_changeDict()], basisCommit="x",
                                    ownerAgentId="agA")
        return ledger, path, gen.generationNo

    def test_writePersistsAndReadsBack(self, tmp_path):
        ledger, path, genNo = self._ledgerWithOneChange(tmp_path)
        ledger.annotateAttemptOutcome(
            genNo, 0, {"gain": 0.05, "hitRate": None, "rolledBack": False})
        reload = GenerationLedger(statePath=path)
        outcome = reload.listAll()[0].changes[0].observedOutcome
        assert outcome == {"gain": 0.05, "hitRate": None, "rolledBack": False}

    def test_terminalRejectedStateAcceptsAnnotation(self, tmp_path):
        ledger, _path, genNo = self._ledgerWithOneChange(tmp_path)
        ledger.markRejected(genNo, "门禁未过")
        gen = ledger.annotateAttemptOutcome(genNo, 0, {"gain": -0.1,
                                                       "rolledBack": True})
        assert gen.status == "rejected"
        assert gen.changes[0].observedOutcome == {"gain": -0.1,
                                                  "rolledBack": True}

    def test_lastWriteWinsPerKeyAndMerges(self, tmp_path):
        ledger, _path, genNo = self._ledgerWithOneChange(tmp_path)
        ledger.annotateAttemptOutcome(genNo, 0, {"gain": 0.1, "hitRate": 0.5})
        ledger.annotateAttemptOutcome(genNo, 0, {"gain": 0.2, "fixed": ["t1"]})
        outcome = ledger.get(genNo).changes[0].observedOutcome
        assert outcome == {"gain": 0.2, "hitRate": 0.5, "fixed": ["t1"]}

    def test_unknownKeyRejected(self, tmp_path):
        ledger, _path, genNo = self._ledgerWithOneChange(tmp_path)
        with pytest.raises(ValueError, match="未知"):
            ledger.annotateAttemptOutcome(genNo, 0, {"bogus": 1})

    def test_badIndexAndUnknownGenerationRejected(self, tmp_path):
        ledger, _path, genNo = self._ledgerWithOneChange(tmp_path)
        with pytest.raises(ValueError):
            ledger.annotateAttemptOutcome(genNo, 5, {"gain": 0.1})
        with pytest.raises(KeyError):
            ledger.annotateAttemptOutcome(999, 0, {"gain": 0.1})


class TestLegacyImportChannel:
    def test_defaultOffLeavesLegacyUntouched(self, monkeypatch, tmp_path):
        _patchSettings(monkeypatch, tmp_path, legacyImport=False)
        legacy = tmp_path / "evolution" / "rsi_generations.json"
        _writeLedgerFile(legacy, [_v1GenerationDict(1)])
        legacyBytes = legacy.read_bytes()

        path = resolveGenerationsPersistencePath(agentId="agA")
        GenerationLedger(statePath=path).listAll()

        assert legacy.read_bytes() == legacyBytes
        assert path is not None
        assert not path.exists()

    def test_enabledImportsAndStampsOwnership(self, monkeypatch, tmp_path):
        _patchSettings(monkeypatch, tmp_path, legacyImport=True)
        legacy = tmp_path / "evolution" / "rsi_generations.json"
        _writeLedgerFile(legacy, [_v1GenerationDict(1), _v1GenerationDict(2)])
        legacyBytes = legacy.read_bytes()

        path = resolveGenerationsPersistencePath(agentId="agA")
        assert path is not None and path.exists()
        gens = GenerationLedger(statePath=path).listAll()
        assert [g.generationNo for g in gens] == [1, 2]
        assert all(g.ownerAgentId == "agA" for g in gens)
        # 原样保留：旧文件逐字节不动。
        assert legacy.read_bytes() == legacyBytes

    def test_enabledSkipsWhenPerAgentFileExists(self, monkeypatch, tmp_path):
        _patchSettings(monkeypatch, tmp_path, legacyImport=True)
        legacy = tmp_path / "evolution" / "rsi_generations.json"
        # landing 先于 legacy 存在（本测试自建 per-agent 账，不经导入通道），
        # 随后的 resolve 才是「文件在场即跳过」的真判据。
        path = resolveGenerationsPersistencePath(agentId="agA")
        gen = GenerationLedger(statePath=path).openGeneration(
            parentNo=None, signals=[], changes=[_changeDict(targetId="own")],
            basisCommit="x", ownerAgentId="agA")
        _writeLedgerFile(legacy, [_v1GenerationDict(1)])

        resolveGenerationsPersistencePath(agentId="agA")
        gens = GenerationLedger(statePath=path).listAll()
        assert [g.generationNo for g in gens] == [gen.generationNo]
        assert gens[0].changes[0].targetId == "own"

    def test_importFailClosedOnCorruptLegacy(self, monkeypatch, tmp_path):
        _patchSettings(monkeypatch, tmp_path, legacyImport=True)
        legacy = tmp_path / "evolution" / "rsi_generations.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text("{not-json", encoding="utf-8")

        path = resolveGenerationsPersistencePath(agentId="agA")
        assert path is not None
        assert not path.exists()
