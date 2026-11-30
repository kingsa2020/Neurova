# -*- coding: utf-8 -*-
"""A0 世代账本按 agent 分文件（写覆盖根修）——红→绿判据。

缺陷现场：生产装配每 agent 各建 ``GenerationLedger`` 实例但 statePath 同一
全局文件（``evolution/rsi_generations.json``），多 agent 并跑时整文件
tmp+replace 相互写覆盖、读侧混入他 agent 行。

修复（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 A0）：
- 路径派生增 agent 段：``rsi_generations/<safeFileName(agentId)>.json``；
- legacy 扁平文件 fail-closed 默认不迁移（原样保留），显式导入通道随 A1；
- env ``NEUROVA_EVOLUTION_GENERATIONS`` 显式路径优先保留；
- 归属缺失（agentId 为空）退化为内存态并留痕，不落共享文件。
"""

from types import SimpleNamespace

import pytest

from neurova.evolution.rsi.generation_ledger import (
    GenerationLedger,
    resolveGenerationsStatePath,
)


def _patchSettings(monkeypatch, *, enabled: bool) -> None:
    """钉住 evolution_settings 读数（resolve 在调用时惰性 from-import）。"""
    monkeypatch.setattr(
        "neurova.evolution.evolution_settings.load_settings",
        lambda: SimpleNamespace(rsi_rollback_persistence_enabled=enabled),
    )


def _cleanEnv(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("NEUROVA_EVOLUTION_GENERATIONS", raising=False)
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    _patchSettings(monkeypatch, enabled=True)


class TestPerAgentLanding:
    def test_twoAgentsResolveDistinctPerAgentFiles(self, monkeypatch, tmp_path):
        _cleanEnv(monkeypatch, tmp_path)
        from neurova.evolution.rsi.generation_ledger import (
            resolveGenerationsPersistencePath,
        )

        pathA = resolveGenerationsPersistencePath(agentId="agA")
        pathB = resolveGenerationsPersistencePath(agentId="agB")
        assert pathA is not None and pathB is not None
        assert pathA != pathB
        assert pathA.parent.name == "rsi_generations"
        assert pathA.name == "agA.json"
        assert pathB.name == "agB.json"

    def test_perAgentFilesNeverClobberEachOther(self, monkeypatch, tmp_path):
        _cleanEnv(monkeypatch, tmp_path)
        from neurova.evolution.rsi.generation_ledger import (
            resolveGenerationsPersistencePath,
        )

        pathA = resolveGenerationsPersistencePath(agentId="agA")
        pathB = resolveGenerationsPersistencePath(agentId="agB")

        ledgerA = GenerationLedger(statePath=pathA)
        genA = ledgerA.openGeneration(parentNo=None, signals=[], changes=[],
                                      basisCommit="aa", roundNo=1)
        ledgerB = GenerationLedger(statePath=pathB)
        genB = ledgerB.openGeneration(parentNo=None, signals=[], changes=[],
                                      basisCommit="bb", roundNo=1)

        # 关键：B 落盘后重读 A 的文件，A 的世代必须原样在账（互不覆盖）。
        reloadA = GenerationLedger(statePath=pathA)
        nosA = [g.generationNo for g in reloadA.listAll()]
        assert nosA == [genA.generationNo]

        reloadB = GenerationLedger(statePath=pathB)
        nosB = [g.generationNo for g in reloadB.listAll()]
        assert nosB == [genB.generationNo]

    def test_envExplicitPathStillWins(self, monkeypatch, tmp_path):
        _cleanEnv(monkeypatch, tmp_path)
        from neurova.evolution.rsi.generation_ledger import (
            resolveGenerationsPersistencePath,
        )

        override = tmp_path / "explicit" / "generations.json"
        monkeypatch.setenv("NEUROVA_EVOLUTION_GENERATIONS", str(override))
        assert resolveGenerationsPersistencePath(agentId="agA") == override

    def test_settingsOffMeansNoPersistence(self, monkeypatch, tmp_path):
        monkeypatch.delenv("NEUROVA_EVOLUTION_GENERATIONS", raising=False)
        monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
        _patchSettings(monkeypatch, enabled=False)
        from neurova.evolution.rsi.generation_ledger import (
            resolveGenerationsPersistencePath,
        )

        assert resolveGenerationsPersistencePath(agentId="agA") is None

    def test_emptyAgentIdDegradesToMemory(self, monkeypatch, tmp_path, caplog):
        _cleanEnv(monkeypatch, tmp_path)
        from neurova.evolution.rsi.generation_ledger import (
            resolveGenerationsPersistencePath,
        )

        with caplog.at_level("WARNING", logger="neurova.evolution.rsi.generation_ledger"):
            assert resolveGenerationsPersistencePath(agentId="  ") is None
        assert any("归属缺失" in rec.message for rec in caplog.records)


class TestLegacyFlatFileFailClosed:
    def test_legacyFlatFileLeftUntouchedByDefault(self, monkeypatch, tmp_path):
        _cleanEnv(monkeypatch, tmp_path)
        from neurova.evolution.rsi.generation_ledger import (
            resolveGenerationsPersistencePath,
        )

        legacy = tmp_path / "evolution" / "rsi_generations.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text('{"legacy": true}', encoding="utf-8")
        legacyBytes = legacy.read_bytes()

        pathA = resolveGenerationsPersistencePath(agentId="agA")
        ledgerA = GenerationLedger(statePath=pathA)
        ledgerA.openGeneration(parentNo=None, signals=[], changes=[],
                               basisCommit="aa")

        # 旧文件逐字节原样保留；新文件不含 legacy 内容。
        assert legacy.read_bytes() == legacyBytes
        assert pathA is not None and pathA.exists()
        assert "legacy" not in pathA.read_text(encoding="utf-8")

    def test_legacyPresenceWarnsWithoutMigrating(self, monkeypatch, tmp_path, caplog):
        _cleanEnv(monkeypatch, tmp_path)
        from neurova.evolution.rsi.generation_ledger import (
            resolveGenerationsPersistencePath,
        )

        legacy = tmp_path / "evolution" / "rsi_generations.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text('{"generations": []}', encoding="utf-8")

        with caplog.at_level("WARNING", logger="neurova.evolution.rsi.generation_ledger"):
            resolveGenerationsPersistencePath(agentId="agA")
        assert any("不迁移" in rec.message for rec in caplog.records)


class TestFileNameSafety:
    def test_safeFileNameStripsSeparators(self, monkeypatch, tmp_path):
        _cleanEnv(monkeypatch, tmp_path)
        from neurova.evolution.rsi.generation_ledger import (
            resolveGenerationsPersistencePath,
            safeFileName,
        )

        cleaned = safeFileName("../../etc/passwd")
        assert "/" not in cleaned and "\\" not in cleaned

        path = resolveGenerationsPersistencePath(agentId="../../etc/passwd")
        assert path is not None
        assert path.parent.name == "rsi_generations"
        assert "/" not in path.name and "\\" not in path.name

    def test_statePathEnvConstructorStillHonored(self, monkeypatch, tmp_path):
        """构造缺省通道（resolveGenerationsStatePath）不受本卡影响。"""
        _cleanEnv(monkeypatch, tmp_path)
        override = tmp_path / "ctor.json"
        monkeypatch.setenv("NEUROVA_EVOLUTION_GENERATIONS", str(override))
        assert resolveGenerationsStatePath() == override
