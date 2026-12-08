#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""静默吞异常棘轮：`except: pass` 只许减少，不许新增。

判据（AGENTS.md §1 第 2 条）：报错要么被根修，要么以诚实形态暴露
（显式 4xx/5xx、not_supported、点名失败原因）；把异常吞成 `pass`
会让故障静默消失——那是"表面抹除"的典型形态。

存量数百处无法一次清零，故以基线棘轮锁定：
- `except_pass_baseline.json` 记录每文件计数与总数（`--write` 生成）；
- 默认模式对比当前树：任何文件计数高于基线、或基线外出现新文件 → 退出 1；
- 计数下降允许（基线不自动收紧）；想收紧时重跑 `--write` 并在提交里说明。

口径：AST 层面 `ExceptHandler.body` 仅一个 `ast.Pass`（注释不进 AST）。
`except: return None` / `except: ...` 不在本棘轮内，另行治理。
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
BASELINE = Path(__file__).resolve().parent / "except_pass_baseline.json"


def countSilentPass(path: Path) -> int:
    """单个文件里 `except ...: pass` 的处数；语法错误按 0（由语法门另行拦）。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return 0
    total = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                total += 1
    return total


def scan(target: Path = TARGET) -> dict[str, int]:
    """返回 {相对仓库根的路径: 处数}，只收录非零文件。"""
    counts: dict[str, int] = {}
    for path in sorted(Path(target).rglob("*.py")):
        n = countSilentPass(path)
        if n:
            try:
                rel = path.relative_to(ROOT).as_posix()
            except ValueError:
                rel = path.as_posix()
            counts[rel] = n
    return counts


def compare(current: dict[str, int], baseline: dict[str, int]) -> list[str]:
    """逐文件比较：高于基线即违规；下降放行。"""
    violations = []
    for path, n in sorted(current.items()):
        allowed = baseline.get(path, 0)
        if n > allowed:
            violations.append(f"{path}: {n} 处 > 基线 {allowed} 处")
    return violations


def loadBaseline() -> dict[str, int]:
    payload = json.loads(BASELINE.read_text(encoding="utf-8"))
    return dict(payload["counts"])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="except: pass 基线棘轮")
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
    baseline = loadBaseline()
    violations = compare(counts, baseline)
    if violations:
        print("静默吞异常新增（except: pass 只许减少）：", file=sys.stderr)
        for item in violations:
            print("  - " + item, file=sys.stderr)
        return 1
    print(f"OK：当前 {sum(counts.values())} 处；基线 {sum(baseline.values())} 处")
    return 0


if __name__ == "__main__":
    sys.exit(main())
