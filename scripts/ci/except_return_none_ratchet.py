#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""静默吞异常棘轮之二：`except ...: return None` 只许减少，不许新增。

与 `except_pass_ratchet.py` 同构：`except: pass` 抹掉的是"有故障"这一事实，
`except: return None` 抹掉的是"失败"与"合法的空值"的区分——两者都是把
异常降级成调用方无法分辨的状态（AGENTS.md §1 第 2 条）。

存量 226 处无法一次清零，故以基线棘轮锁定：任何文件计数高于基线、
或基线外新文件出现即退出 1；计数下降允许。口径：`ExceptHandler.body`
仅一个 `return None`（含 `return` 无值）的语句。
"""

from __future__ import annotations

import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import argparse
import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "neurova"
BASELINE = Path(__file__).resolve().parent / "except_return_none_baseline.json"


def _isReturnNone(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.Return):
        return False
    return stmt.value is None or (isinstance(stmt.value, ast.Constant) and stmt.value.value is None)


def countSilentNone(path: Path) -> int:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, UnicodeDecodeError):
        return 0
    return sum(
        1 for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler)
        and len(node.body) == 1
        and _isReturnNone(node.body[0])
    )


def scan(target: Path = TARGET) -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in sorted(Path(target).rglob("*.py")):
        n = countSilentNone(path)
        if n:
            try:
                rel = path.relative_to(ROOT).as_posix()
            except ValueError:
                rel = path.as_posix()
            counts[rel] = n
    return counts


def compare(current: dict[str, int], baseline: dict[str, int]) -> list[str]:
    return [
        f"{path}: {n} 处 > 基线 {baseline.get(path, 0)} 处"
        for path, n in sorted(current.items())
        if n > baseline.get(path, 0)
    ]


def loadBaseline() -> dict[str, int]:
    return dict(json.loads(BASELINE.read_text(encoding="utf-8"))["counts"])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="except: return None 基线棘轮")
    parser.add_argument("--write", action="store_true", help="把当前树写为新基线")
    args = parser.parse_args(argv)
    counts = scan()
    if args.write:
        payload = {"total": sum(counts.values()), "counts": counts}
        BASELINE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"基线已写入 {BASELINE}：total={payload['total']} files={len(counts)}")
        return 0
    violations = compare(counts, loadBaseline())
    if violations:
        print("静默 return None 新增（只许减少）：", file=sys.stderr)
        for item in violations:
            print("  - " + item, file=sys.stderr)
        return 1
    print(f"OK：当前 {sum(counts.values())} 处；基线 {sum(loadBaseline().values())} 处")
    return 0


if __name__ == "__main__":
    sys.exit(main())
