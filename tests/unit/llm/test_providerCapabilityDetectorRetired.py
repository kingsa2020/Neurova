# -*- coding: utf-8 -*-
"""退役守卫：旧离线探测栈 `neurova/llm/providers/capability_detector.py` 已退役。

未接线事实：生产零 import 且被 `test_capability_cache_single_source` 明令禁止；
现役模型能力面是 `neurova/llm/capability_detector.py`（静态目录/名称推断 +
`provider_manager` 的 multimodal/output-limit 实时探测 + `model_capability_cache`）。
旧探测栈的 8 项 runtime probe / 内嵌 CapabilityCache 无消费者，删除后不得回树。
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
OLD_PATH = REPO / "neurova" / "llm" / "providers" / "capability_detector.py"
OLD_DOTTED = "neurova.llm.providers.capability_detector"


def _productionImporters() -> list[str]:
    offenders = []
    for path in (REPO / "neurova").rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for mod in modules:
                if mod == OLD_DOTTED or mod.startswith(OLD_DOTTED + "."):
                    offenders.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
    return offenders


class TestProviderCapabilityDetectorRetired:
    def testOldFileIsGone(self):
        assert not OLD_PATH.is_file(), "providers/capability_detector.py 已退役，不得回树"

    def testOldModuleUnresolvable(self):
        try:
            spec = importlib.util.find_spec(OLD_DOTTED)
        except (ModuleNotFoundError, ValueError):
            spec = None
        assert spec is None, f"旧探测栈仍可解析：{OLD_DOTTED}"

    def testNoProductionImportersOrStalePathComments(self):
        assert _productionImporters() == [], f"生产仍在 import 旧探测栈：{_productionImporters()}"
        offenders = []
        for path in (REPO / "neurova").rglob("*.py"):
            if "providers/capability_detector" in path.read_text(encoding="utf-8", errors="replace"):
                offenders.append(path.relative_to(REPO).as_posix())
        assert offenders == [], f"生产源码仍引用已退役旧路径：{offenders}"

    def testActiveDetectorStillInService(self):
        active = REPO / "neurova" / "llm" / "capability_detector.py"
        assert active.is_file(), "现役 llm/capability_detector.py 不可丢失"
        tree = ast.parse(active.read_text(encoding="utf-8"))
        names = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
        assert {"detect_model_capabilities", "infer_capabilities", "lookup_model_preset"} <= names
        assert (REPO / "neurova" / "llm" / "model_capability_cache.py").is_file()
        provider_manager = (REPO / "neurova" / "llm" / "provider_manager.py").read_text(encoding="utf-8")
        assert "from neurova.llm.capability_detector import" in provider_manager

    def testBaselineAndDclGuardCleaned(self):
        import json

        baseline = json.loads((REPO / "scripts" / "ci" / "except_pass_baseline.json").read_text(encoding="utf-8"))
        assert "neurova/llm/providers/capability_detector.py" not in baseline.get("counts", {})
        dcl_guard = (REPO / "tests" / "unit" / "core" / "test_dcl_singleton_rlock.py").read_text(encoding="utf-8")
        assert "providers.capability_detector" not in dcl_guard, "DCL 守卫仍登记已退役模块锁"
