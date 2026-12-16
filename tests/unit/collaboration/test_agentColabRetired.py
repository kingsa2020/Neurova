# -*- coding: utf-8 -*-
"""退役守卫：`neurova/execution_engine/agent_colab.py` 旧协作计划骨架已退役。

未接线事实：仅它自己的测试导入，生产零消费者、无端点/调度/权限；
现役多 Agent 协作由 neurova/collaboration/ 与 swarm 承担。模块删除后不得回树。
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MODULE_PATH = REPO / "neurova" / "execution_engine" / "agent_colab.py"
MODULE_DOTTED = "neurova.execution_engine.agent_colab"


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


class TestAgentColabRetired:
    def testFileIsGone(self):
        assert not MODULE_PATH.is_file(), "agent_colab.py 旧协作计划骨架已退役，不得回树"

    def testModuleUnresolvable(self):
        try:
            spec = importlib.util.find_spec(MODULE_DOTTED)
        except (ModuleNotFoundError, ValueError):
            spec = None
        assert spec is None, f"退役模块仍可解析：{MODULE_DOTTED}"

    def testNoProductionImporters(self):
        assert _productionImporters() == [], f"生产代码仍在 import 退役模块：{_productionImporters()}"

    def testPackageDocDoesNotAdvertiseIt(self):
        package = REPO / "neurova" / "execution_engine" / "__init__.py"
        text = package.read_text(encoding="utf-8")
        assert "agent_colab: 多Agent协作引擎" not in text, "包 docstring 仍在宣传退役模块"

    def testExceptBaselineCleaned(self):
        import json

        baseline = json.loads((REPO / "scripts" / "ci" / "except_pass_baseline.json").read_text(encoding="utf-8"))
        assert "neurova/execution_engine/agent_colab.py" not in baseline.get("counts", {}), (
            "退役模块仍占吞异常棘轮基线键，基线与树不一致"
        )

    def testActiveCollaborationStillPresent(self):
        assert (REPO / "neurova" / "collaboration" / "__init__.py").is_file(), "现役协作模块不应受影响"
