# -*- coding: utf-8 -*-
"""静默 `except: return None` 基线棘轮守卫（T5）。

存量锁定、只减不增；新增落点必须让"失败"与"合法的空值"可区分
（显式错误码/异常/结构化结果），不得继续把异常降级为 None。
本文件同时自证棘轮有齿（空基线下合成新文件必被抓到）。
"""

from pathlib import Path

from scripts.ci import except_return_none_ratchet as ratchet


def testCurrentTreeAtOrBelowBaseline():
    assert ratchet.compare(ratchet.scan(), ratchet.loadBaseline()) == [], (
        "新增了 except: return None —— 失败要与合法空值可区分（AGENTS.md §1 第 2 条）"
    )


def testRatchetCatchesNewSite(tmp_path):
    pkg = tmp_path / "neurova"
    pkg.mkdir()
    (pkg / "newmod.py").write_text(
        "def f():\n    try:\n        return 1\n    except Exception:\n        return None\n",
        encoding="utf-8",
    )
    current = ratchet.scan(pkg)
    assert current, "扫描面没读到临时文件——棘轮会空转"
    assert ratchet.compare(current, {}), "空基线下新落点必须被抓到"


def testRatchetAllowsDecrease():
    assert ratchet.compare({"neurova/a.py": 1}, {"neurova/a.py": 3}) == []


def testBaselineTotalMatchesCounts():
    payload = __import__("json").loads(Path(ratchet.BASELINE).read_text(encoding="utf-8"))
    assert payload["total"] == sum(payload["counts"].values())
