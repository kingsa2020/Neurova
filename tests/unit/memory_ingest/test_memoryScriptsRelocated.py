# -*- coding: utf-8 -*-
"""退役/迁移守卫：离线记忆种子脚本已移出生产包 `neurova/memory/scripts/`。

裁定事实（2026-12-17）：`neurova/memory/scripts/` 不是运行时未接线能力，而是
一次性离线种子/个人故事脚本（8 个 run-on-import 写库脚本 + `seed_db_landing.py`
落点单点）；生产零 import，却因 import 即执行长期挂在静态门豁免里。现迁至
`scripts/legacy/memory_seed/` 留档（不再位于 `neurova` 包内），过时的
`verify_channels.py` 直接删除。旧包不得回树，也不得再被生产或测试 import。
"""

from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path

from neurova.core import ast_scan

REPO = Path(__file__).resolve().parents[3]
OLD_DIR = REPO / "neurova" / "memory" / "scripts"
OLD_DOTTED = "neurova.memory.scripts"
LEGACY_DIR = REPO / "scripts" / "legacy" / "memory_seed"
SEED_SCRIPTS = (
    "init_db",
    "init_memories",
    "save_guardian_story",
    "save_kai_letter",
    "save_kai_letter_3",
    "save_precious_memories",
    "save_tonight_story",
    "save_vue_frontend_memories",
)


class TestMemoryScriptsRelocated:
    def testOldPackageDirectoryIsGone(self):
        assert not OLD_DIR.exists(), "neurova/memory/scripts 已迁出生产包，不得回树"

    def testOldModuleUnresolvable(self):
        try:
            spec = importlib.util.find_spec(OLD_DOTTED)
        except (ModuleNotFoundError, ValueError):
            spec = None
        assert spec is None, f"旧种子脚本包仍可解析：{OLD_DOTTED}"

    def testNoProductionOrTestImporters(self):
        production = ast_scan.importersOfModule(REPO / "neurova", OLD_DOTTED)
        tests = ast_scan.importersOfModule(REPO / "tests", OLD_DOTTED)
        assert production == [], f"生产仍在 import 已迁出的种子脚本包：{production}"
        assert tests == [], f"测试仍在 import 已迁出的种子脚本包：{tests}"

    def testNoProductionStalePathReferences(self):
        surface = ast_scan.filesUnder(REPO / "neurova", ".py")
        assert len(surface) > 500, f"扫描面现读 {len(surface)} 档（根写错时零命中不算干净）"
        refs = ast_scan.sourceRefsUnder(
            REPO / "neurova", ".py", hints=("memory.scripts", "memory/scripts")
        )
        offenders = [
            ref.path.relative_to(REPO).as_posix()
            for ref in refs
            if "memory.scripts" in ref.code or "memory/scripts" in ref.code
        ]
        assert offenders == [], f"生产源码仍引用旧种子脚本路径：{offenders}"

    def testLegacyLocationHoldsExpectedScripts(self):
        assert (REPO / "scripts" / "legacy" / "__init__.py").is_file()
        assert (LEGACY_DIR / "__init__.py").is_file()
        assert (LEGACY_DIR / "seed_db_landing.py").is_file(), "落点单点随迁丢失"
        for name in SEED_SCRIPTS:
            assert (LEGACY_DIR / f"{name}.py").is_file(), f"离线种子脚本迁丢：{name}"

    def testLegacySeedScriptsUseNewLandingImport(self):
        expected = "from scripts.legacy.memory_seed.seed_db_landing import seedDbPath"
        for name in SEED_SCRIPTS:
            source = (LEGACY_DIR / f"{name}.py").read_text(encoding="utf-8")
            assert expected in source, f"{name}.py 未改指新落点单点"
            assert "neurova.memory.scripts" not in source, f"{name}.py 仍引用旧包路径"

    def testVerifyChannelsIsDeleted(self):
        assert not (OLD_DIR / "verify_channels.py").exists()
        assert not (LEGACY_DIR / "verify_channels.py").exists(), "过时的 verify_channels.py 应直接删除"
        zcode_guard = (REPO / "tests" / "unit" / "ci" / "test_zcodeignore_source_coverage.py").read_text(
            encoding="utf-8"
        )
        assert "verify_channels.py" not in zcode_guard, "可见性守卫仍登记已删除的 verify_channels.py"
        assert "scripts/legacy/memory_seed/seed_db_landing.py" in zcode_guard, (
            "可见性守卫未把迁入的 legacy 脚本纳入检查"
        )

    def testNewLandingModuleImportsAndProvidesSinglePoint(self):
        module = importlib.import_module("scripts.legacy.memory_seed.seed_db_landing")
        assert callable(module.seedDbPath)
        assert module.SEED_DB_NAME == "yi_ling_memory.db"
        assert callable(module.legacySeedDir)

    def testStaticGateDropsLegacyExemption(self):
        gate = (REPO / "scripts" / "ci_static_gate.py").read_text(encoding="utf-8")
        assert "IMPORT_EXCLUDE_SUBSTRINGS" not in gate, "静态门仍保留已迁出脚本的导入豁免"
        assert "memory.scripts" not in gate and "memory/scripts" not in gate

    def testProtectedSeedLandingTestsUseNewImport(self):
        for rel in (
            "tests/unit/memory_ingest/test_seed_db_landing_relocation.py",
            "tests/unit/memory_ingest/test_seed_db_landing_companion.py",
        ):
            source = (REPO / rel).read_text(encoding="utf-8")
            assert "from scripts.legacy.memory_seed import seed_db_landing" in source
            assert "neurova.memory.scripts" not in source
        orphan = (REPO / "tests" / "unit" / "test_sqlite_orphan_tables.py").read_text(encoding="utf-8")
        assert "scripts.legacy.memory_seed.init_db" in orphan
        manual = (REPO / "tests" / "manual" / "seed_memory_pair_relocation_290.py").read_text(
            encoding="utf-8"
        )
        assert "from scripts.legacy.memory_seed import seed_db_landing" in manual
