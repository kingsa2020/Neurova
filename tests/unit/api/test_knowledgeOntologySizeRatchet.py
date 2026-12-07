# -*- coding: utf-8 -*-
"""knowledge_ontology.py 尺寸棘轮（T6 第三刀，范式对齐 console/app/mobile_pairing）。

只降不升：知识包段已迁出，新逻辑请落独立模块，不回填本文件。
"""

import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TARGET = PROJECT_ROOT / "neurova" / "api" / "endpoints" / "knowledge_ontology.py"
BASELINE = Path(__file__).resolve().parent / "knowledge_ontology_size_baseline.json"


def _load():
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def testKnowledgeOntologyNotAboveBaseline():
    last = _load()["history"][-1]
    actual = len(TARGET.read_text(encoding="utf-8", errors="replace").splitlines())
    assert actual <= last["lines"], (
        f"knowledge_ontology 行数回涨: {actual} > {last['lines']}——新逻辑请落独立模块"
    )


def testHistoryMonotonic():
    """默认只降不升；集成分支并入主线新增端点时，允许**一条带 `rebased` 理由**的
    基线重定（数字与理由都留在 history 里，普通阶段仍禁回升）。"""
    hist = _load()["history"]
    for prev, nxt in zip(hist, hist[1:]):
        if nxt.get("rebased"):
            continue
        assert nxt["lines"] <= prev["lines"], (
            f"history 回升: {prev.get('phase')}={prev['lines']} -> {nxt.get('phase')}={nxt['lines']}"
        )
