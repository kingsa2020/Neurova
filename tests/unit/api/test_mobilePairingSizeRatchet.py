# -*- coding: utf-8 -*-
"""mobile_pairing.py 尺寸棘轮（T6 首刀，范式对齐 console/app）。

只降不升：每次迁出追加一条 history；新逻辑落独立模块，不回填。
"""

import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TARGET = PROJECT_ROOT / "neurova" / "api" / "endpoints" / "mobile_pairing.py"
BASELINE = Path(__file__).resolve().parent / "mobile_pairing_size_baseline.json"


def _load():
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def testMobilePairingNotAboveBaseline():
    last = _load()["history"][-1]
    actual = len(TARGET.read_text(encoding="utf-8", errors="replace").splitlines())
    assert actual <= last["lines"], (
        f"mobile_pairing 行数回涨: {actual} > {last['lines']}——新逻辑请落 mobile_pairing_tokens 等独立模块"
    )


def testHistoryMonotonic():
    hist = _load()["history"]
    for prev, nxt in zip(hist, hist[1:]):
        assert nxt["lines"] <= prev["lines"], (
            f"history 回升: {prev.get('phase')}={prev['lines']} -> {nxt.get('phase')}={nxt['lines']}"
        )
