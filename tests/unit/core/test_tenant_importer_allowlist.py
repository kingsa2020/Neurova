# -*- coding: utf-8 -*-
"""事实引擎 importer allowlist 守卫（specs/2026-12-31 §6.3 / §7 Batch 3）。

业务模块不得新增直接 import 事实存储引擎（KnowledgeFactStore/get_knowledge_fact_store）；
存量 70 个直连入口冻结在 `tenant_fact_importer_allowlist.json`，迁到 scoped 仓储后
逐条销账并下调 ratchetCeiling。新直连即红。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from neurova.core.ast_scan import parseSource

REPO = Path(__file__).resolve().parents[3]
NEUROVA_DIR = REPO / "neurova"
ALLOWLIST_PATH = Path(__file__).resolve().parent / "tenant_fact_importer_allowlist.json"
FACT_SYMBOLS = {"get_knowledge_fact_store", "KnowledgeFactStore", "KnowledgeFactRepository"}


def _importedFactSymbols(source: str) -> list:
    tree = parseSource(source)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if (
                module.startswith("neurova.knowledge.foundation")
                or module.startswith(".foundation")
                or module.startswith("..foundation")
                or "knowledge_facts" in module
            ):
                for alias in node.names:
                    if alias.name in FACT_SYMBOLS:
                        found.add(alias.name)
    return sorted(found)


def _actualImporters() -> dict:
    actual = {}
    for path in NEUROVA_DIR.rglob("*.py"):
        rel = path.relative_to(REPO).as_posix()
        if rel == "neurova/knowledge/foundation/knowledge_facts.py":
            continue
        symbols = _importedFactSymbols(path.read_text(encoding="utf-8", errors="replace"))
        if symbols:
            actual[rel] = symbols
    return actual


def _baseline() -> dict:
    return json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))


def test_factEngineImportersMatchFrozenAllowlist():
    data = _baseline()
    expected = {entry["file"]: entry["symbols"] for entry in data["entries"]}
    actual = _actualImporters()
    added = sorted(set(actual) - set(expected))
    removed = sorted(set(expected) - set(actual))
    assert not added, "新增业务模块直连事实存储引擎（应改走 KnowledgeFactRepository）：%r" % added[:20]
    assert not removed, "allowlist 有已消失条目（迁移后请销账并下调 ratchetCeiling）：%r" % removed[:20]
    changed = sorted(k for k in actual if actual[k] != expected.get(k))
    assert not changed, "存量导入符号变化（须同步基线并说明）：%r" % changed[:20]
    assert data["ratchetCeiling"] == len(data["entries"])


def test_importerGuardCatchesSyntheticNewDirectImport():
    synthetic = "from neurova.knowledge.foundation import get_knowledge_fact_store\n"
    assert _importedFactSymbols(synthetic) == ["get_knowledge_fact_store"]
