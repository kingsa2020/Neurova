# -*- coding: utf-8 -*-
"""console.py 尺寸棘轮（批次 5，范式对齐 test_agent_core_size_ratchet）。

基线自历史末条单调锁定：每次拆分追加一条 history（只降不升），
修改基线来放行回填＝未完成拆分。
"""

import ast
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TARGET = PROJECT_ROOT / "neurova" / "api" / "endpoints" / "console.py"
BASELINE = Path(__file__).resolve().parent / "console_size_baseline.json"


def _measure() -> dict:
    src = TARGET.read_text(encoding="utf-8")
    tree = ast.parse(src)
    routes = blobs = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr in ("get", "post", "put", "delete", "patch", "websocket"):
                    routes += 1
                if isinstance(dec, ast.Attribute) and dec.attr in ("get", "post", "put", "delete", "patch", "websocket"):
                    routes += 1
    return {"console_lines": len(src.splitlines()), "router_decorators": routes}


def _load():
    assert BASELINE.exists(), "console 尺寸基线丢失——见 tests/unit/api/console_size_baseline.json"
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def test_baseline_schema():
    data = _load()
    assert data.get("schema") == 1
    assert isinstance(data.get("history"), list) and data["history"]


def test_lines_not_above_last_recorded():
    last = _load()["history"][-1]
    actual = _measure()
    assert actual["console_lines"] <= last["console_lines"], (
        f"console_lines 回涨: {actual['console_lines']} > {last['console_lines']}——"
        "新代码请落 console_runs/console_sse 或独立端点模块"
    )
    assert actual["router_decorators"] <= last["router_decorators"], (
        f"router_decorators 回涨: {actual['router_decorators']} > {last['router_decorators']}"
    )


def test_history_monotonic_non_increasing():
    hist = _load()["history"]
    for prev, nxt in zip(hist, hist[1:]):
        for key in ("console_lines", "router_decorators"):
            assert nxt[key] <= prev[key], (
                f"history 中 {key} 回升: {prev.get('phase')}={prev[key]} -> "
                f"{nxt.get('phase')}={nxt[key]}。基线只许改小。"
            )
