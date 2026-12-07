# -*- coding: utf-8 -*-
"""builtin_tools.py 尺寸棘轮（T6 第二刀，范式对齐 console/app/mobile_pairing）。

只降不升：schema 数据已迁出到 builtin_tool_schema_catalog，新 schema 请落 catalog，
新逻辑落独立模块，不回填本文件。
"""

import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TARGET = PROJECT_ROOT / "neurova" / "builtin_tools.py"
BASELINE = Path(__file__).resolve().parent / "builtin_tools_size_baseline.json"


def _load():
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def testBuiltinToolsNotAboveBaseline():
    last = _load()["history"][-1]
    actual = len(TARGET.read_text(encoding="utf-8", errors="replace").splitlines())
    assert actual <= last["lines"], (
        f"builtin_tools 行数回涨: {actual} > {last['lines']}——schema 请落 catalog，逻辑请落独立模块"
    )


def testHistoryMonotonic():
    hist = _load()["history"]
    for prev, nxt in zip(hist, hist[1:]):
        assert nxt["lines"] <= prev["lines"], (
            f"history 回升: {prev.get('phase')}={prev['lines']} -> {nxt.get('phase')}={nxt['lines']}"
        )
