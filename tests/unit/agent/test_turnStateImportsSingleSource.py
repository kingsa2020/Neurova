# -*- coding: utf-8 -*-
"""turn_state 门面的导入单源守卫（T4 重定义批）。

`turn_state.py` 顶层已从 `core.turn_context` 导入全部所需函数；方法体里
逐个再 `from neurova.core.turn_context import ...` 形成 13 处同名重定义
（pyflakes `redefinition of unused`），读者会误以为存在循环依赖才必须
延迟导入。现场核对：turn_context 不反向依赖 turn_state，顶层导入即可。
"""

import ast
import pytest
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TARGET = PROJECT_ROOT / "neurova" / "agent" / "turn_state.py"


def _functionLocalTurnContextImports() -> list[str]:
    tree = ast.parse(TARGET.read_text(encoding="utf-8"))
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                if isinstance(child, ast.ImportFrom) and (child.module or "").endswith("core.turn_context"):
                    hits.append(f"{TARGET.name}:{child.lineno}")
    return hits


def testNoFunctionLocalTurnContextImports():
    hits = _functionLocalTurnContextImports()
    assert hits == [], "turn_state 方法体内仍有重复导入（顶层已导入）:\n" + "\n".join(hits)


@pytest.mark.timeout(20)
def testPyflakesReportsNoRedefinitionInTurnState():
    out = subprocess.run(
        [sys.executable, "-m", "pyflakes", str(TARGET)],
        cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=15, env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
    )
    leftovers = [l for l in out.stdout.splitlines() if "redefinition of unused" in l]
    assert leftovers == [], "pyflakes 仍报重定义:\n" + "\n".join(leftovers)
