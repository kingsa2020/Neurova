# -*- coding: utf-8 -*-
"""pyflakes 重定义棘轮（T4 第三批）。

顶层已导入、函数体内又 `import` 同名 stdlib 模块属于纯冗余（启动成本已付、
不留延迟收益），本批清零该类；剩余为跨模块延迟导入（可能承载循环规避/
可选依赖语义），不机械合并，以基线锁定只减不增。

判据同源 pyflakes 输出 `redefinition of unused`（不另造 AST 规则）。
"""

import json
import subprocess
import pytest
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BASELINE = Path(__file__).resolve().parent / "pyflakes_redefinition_baseline.json"


@pytest.mark.timeout(20)
def _countRedefinitions() -> int:
    out = subprocess.run(
        [sys.executable, "-m", "pyflakes", "neurova"],
        cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=15, env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
    )
    return sum(1 for line in out.stdout.splitlines() if "redefinition of unused" in line)


def testRedefinitionCountNotAboveBaseline():
    payload = json.loads(BASELINE.read_text(encoding="utf-8"))
    actual = _countRedefinitions()
    assert actual <= payload["count"], (
        f"pyflakes 重定义 {actual} 处 > 基线 {payload['count']}——"
        "新增同名重定义请先删顶层或局部其中一份（单一绑定）"
    )
