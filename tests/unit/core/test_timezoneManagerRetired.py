# -*- coding: utf-8 -*-
"""退役守卫：`neurova/core/timezone_manager.py` 未接线，已退役。

能力替代现状：
- 系统时区注入：`context/orchestrator_prompt.py::_get_local_timezone_name()`；
- 定时任务时区：`agent/scheduler.py::ScheduleConfig.timezone` 与 `projects_api`；
- 本模块无生产消费者、无用户时区持久化/API；删除后不得回树，也不得被生产 import。
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MODULE_PATH = REPO / "neurova" / "core" / "timezone_manager.py"
MODULE_DOTTED = "neurova.core.timezone_manager"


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
                if mod == MODULE_DOTTED or mod.startswith(MODULE_DOTTED + "."):
                    offenders.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
    return offenders


class TestTimezoneManagerRetired:
    def testFileIsGone(self):
        assert not MODULE_PATH.is_file(), "timezone_manager.py 未接线已退役，不得回树"

    def testModuleUnresolvable(self):
        try:
            spec = importlib.util.find_spec(MODULE_DOTTED)
        except (ModuleNotFoundError, ValueError):
            spec = None
        assert spec is None, f"退役模块仍可解析：{MODULE_DOTTED}"

    def testNoProductionImporters(self):
        assert _productionImporters() == [], f"生产代码仍在 import 退役模块：{_productionImporters()}"

    def testOrchestratorAndSchedulerOwnTimezones(self):
        prompt = (REPO / "neurova" / "context" / "orchestrator_prompt.py").read_text(encoding="utf-8")
        prompt_ast = ast.parse(prompt)
        names = {
            n.name for n in ast.walk(prompt_ast)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        assert "_get_local_timezone_name" in names, "编排器本地时区解析能力丢失"

        scheduler = (REPO / "neurova" / "agent" / "scheduler.py").read_text(encoding="utf-8")
        assert "timezone: str = \"Asia/Shanghai\"" in scheduler, "调度器任务时区能力丢失"
