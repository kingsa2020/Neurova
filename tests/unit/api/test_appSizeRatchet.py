# -*- coding: utf-8 -*-
"""app.py 尺寸棘轮（批次 5 第二刀，范式对齐 console 棘轮）。

基线只降不升：每次装配迁出追加一条 history（行数只许变小），
修改基线来放行回填＝未完成拆分。
"""

import ast
import json
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TARGET = PROJECT_ROOT / "neurova" / "api" / "app.py"
BASELINE = Path(__file__).resolve().parent / "app_size_baseline.json"

# create_app 之前已启动的进程级组件数？不——这里钉住的是**行数**；
# create_app 本身的行数单独记录（装配收缩到此之前先看行数下降）。
def _measure() -> dict:
    src = TARGET.read_text(encoding="utf-8")
    tree = ast.parse(src)
    create_span = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "create_app":
            create_span = node.end_lineno - node.lineno + 1
            break
    assert create_span is not None, "create_app 不在 app.py 顶层——棘轮失真，先修棘轮"
    return {"app_lines": len(src.splitlines()), "create_app_lines": create_span}


def _load():
    assert BASELINE.exists(), "app 尺寸基线丢失——见 tests/unit/api/app_size_baseline.json"
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def test_baseline_schema():
    data = _load()
    assert data.get("schema") == 1
    assert isinstance(data.get("history"), list) and data["history"]


@pytest.mark.parametrize("key", ["app_lines", "create_app_lines"])
def test_lines_not_above_last_recorded(key):
    last = _load()["history"][-1]
    actual = _measure()[key]
    assert actual <= last[key], (
        f"{key} 回涨: 实测 {actual} > 基线 {last[key]}——"
        "app.py 装配新逻辑请落独立模块（health_checks 路由装配等），不要回填 app.py"
    )


def test_history_monotonic_non_increasing():
    hist = _load()["history"]
    for prev, nxt in zip(hist, hist[1:]):
        for key in ("app_lines", "create_app_lines"):
            assert nxt[key] <= prev[key], (
                f"history 中 {key} 回升: {prev.get('phase')}={prev[key]} -> "
                f"{nxt.get('phase')}={nxt[key]}。基线只许改小。"
            )
