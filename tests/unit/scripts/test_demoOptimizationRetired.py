# -*- coding: utf-8 -*-
"""D05：优化演示脚本退役守卫。

`scripts/demo_optimization.py` 演示的两个模块（`neurova.core.task_scheduler`、
`neurova.core.monitoring`）在仓内从未存在，主流程两处分支都只能落入
`ImportError` 后直接返回；该脚本无活跃文档/流水线入口，按 R8 退役删除。
"""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
RETIRED_SCRIPT = REPO_ROOT / "scripts" / "demo_optimization.py"
DEAD_MODULES = (
    "neurova.core.task_scheduler",
    "neurova.core.monitoring",
)
SCAN_ROOTS = ("scripts", "neurova", "tests")


def _importedDeadModules(tree: ast.AST) -> list[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for dead in DEAD_MODULES:
                if module == dead or module.startswith(dead + "."):
                    found.add(dead)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                for dead in DEAD_MODULES:
                    if alias.name == dead or alias.name.startswith(dead + "."):
                        found.add(dead)
    return sorted(found)


def testRetiredDemoScriptIsGone():
    assert not RETIRED_SCRIPT.exists(), (
        "scripts/demo_optimization.py 仍在磁盘上——它演示的两个运行模块从未存在"
    )
    try:
        spec = importlib.util.find_spec("scripts.demo_optimization")
    except ModuleNotFoundError:
        spec = None
    assert spec is None, f"scripts.demo_optimization 仍可导入：{spec}"


def testNoCodeImportsMissingDemoModules():
    offenders = []
    for root in SCAN_ROOTS:
        for path in (REPO_ROOT / root).rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
            except SyntaxError:
                continue
            hits = _importedDeadModules(tree)
            if hits:
                offenders.append(
                    f"{path.relative_to(REPO_ROOT).as_posix()}: {hits}"
                )
    assert offenders == [], (
        "仍有代码导入不存在的演示模块（注释/文档解释不算）：\n" + "\n".join(offenders)
    )


def testDeadModuleScannerHasTeeth():
    assert _importedDeadModules(
        ast.parse("from neurova.core.monitoring import get_system_monitor")
    ) == ["neurova.core.monitoring"]
    assert _importedDeadModules(
        ast.parse("import neurova.core.task_scheduler")
    ) == ["neurova.core.task_scheduler"]
    assert _importedDeadModules(
        ast.parse("from neurova.agent.scheduler import TaskScheduler")
    ) == []
