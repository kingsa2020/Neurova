# -*- coding: utf-8 -*-
"""静默吞异常棘轮守卫（审计 2026-12-03 §6.2 / 批次 5）。

存量 `except: pass` 以基线锁定（`scripts/ci/except_pass_baseline.json`），
只许减少；新增落点必须改为诚实暴露或带 logger 的理由化吞异常。
本文件同时自证棘轮有齿：空基线下新文件会被抓到，计数下降则放行。
"""

import json
from pathlib import Path

from scripts.ci import except_pass_ratchet as ratchet


def testCurrentTreeAtOrBelowBaseline():
    current = ratchet.scan()
    baseline = ratchet.loadBaseline()
    assert ratchet.compare(current, baseline) == [], (
        "新增了 except: pass —— 报错要么根修，要么诚实暴露（AGENTS.md §1 第 2 条）"
    )


def testRatchetCatchesNewSilentPass(tmp_path):
    pkg = tmp_path / "neurova"
    pkg.mkdir()
    (pkg / "newmod.py").write_text(
        "try:\n    x = 1\nexcept Exception:\n    pass\n", encoding="utf-8"
    )
    current = ratchet.scan(pkg)
    assert current, "扫描面没读到临时文件——棘轮会空转"
    assert ratchet.compare(current, {}), "空基线下新落点必须被抓到——否则棘轮无齿"


def testRatchetAllowsDecrease():
    assert ratchet.compare({"neurova/a.py": 1}, {"neurova/a.py": 3}) == []


def testBaselineTotalMatchesCounts():
    payload = json.loads(Path(ratchet.BASELINE).read_text(encoding="utf-8"))
    assert payload["total"] == sum(payload["counts"].values()), "基线 total 与逐文件计数不一致"
