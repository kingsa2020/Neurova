#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pyflakes 增量门（批次 5）：只拦相对基线**新增行**上的 F401/F841。

存量 F401/F841 数百处无法一次清零；本门不碰存量，只保证新增/改动行干净：
- 基线 ref（默认 `origin/main`）→ `git merge-base HEAD <base>`；
- `git diff --unified=0 --no-renames <base>...HEAD` 解析每文件的新增行号集；
- 对已改动的 `.py` 跑 pyflakes，F401/F841 命中新增行 → 退出 1。

接线前置（本卡只落脚本+纯函数测试，不接 CI）：
- GitHub actions/checkout 默认 depth=1，需 `fetch-depth: 0` 保留 merge-base；
- cnb 流水线克隆深度未证实，需先验证 `origin/main` 可解析再同命令接入。
两处以同一命令接线，禁止只放一侧。
"""

from __future__ import annotations

import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import argparse
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET_CODES = ("F401", "F841")
# 本机/CI 的 pyflakes 只出文本消息、不出代码（实测 2026-12-05），故双通道识别：
# 带代码前缀走码匹配，无码走消息特征匹配。
_F401_MSG = "imported but unused"
_F841_MSG = "assigned to but never used"

_DIFF_HEADER = re.compile(r"^\+\+\+ b/(.+)$")
_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_FINDING = re.compile(r"^([^:]+):(\d+):(\d+): (.*)$")


def parseAddedLines(diff_text: str) -> dict[str, set[int]]:
    """统一 diff（--unified=0）→ {新路径: 新增行号集}。删除行与上下文不计。"""
    added: dict[str, set[int]] = {}
    current_path: str | None = None
    new_lineno = 0
    for line in diff_text.splitlines():
        header = _DIFF_HEADER.match(line)
        if header:
            current_path = header.group(1)
            continue
        hunk = _HUNK_HEADER.match(line)
        if hunk:
            new_lineno = int(hunk.group(1))
            continue
        if current_path is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            added.setdefault(current_path, set()).add(new_lineno)
            new_lineno += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
        elif line.startswith("\\"):
            continue
        else:
            new_lineno += 1
    return {path: lines for path, lines in added.items() if lines}


def _findingCode(message: str) -> str | None:
    """pyflakes 行 → F401/F841/None（兼容带码与纯消息两种输出）。"""
    if message.startswith("F401"):
        return "F401"
    if message.startswith("F841"):
        return "F841"
    if _F401_MSG in message:
        return "F401"
    if _F841_MSG in message:
        return "F841"
    return None


def findNewViolations(pyflakes_output: str, added: dict[str, set[int]]) -> list[str]:
    """新增行上的 F401/F841 原文行；存量行与删除行不报。"""
    violations: list[str] = []
    for raw in pyflakes_output.splitlines():
        finding = _FINDING.match(raw)
        if not finding:
            continue
        path, lineno, message = finding.group(1), int(finding.group(2)), finding.group(4)
        if _findingCode(message) in TARGET_CODES and lineno in added.get(path, set()):
            violations.append(raw)
    return violations


def changedPyFiles(added: dict[str, set[int]]) -> list[str]:
    return sorted(p for p in added if p.endswith(".py"))


def runPyflakes(files: list[str]) -> str:
    if not files:
        return ""
    proc = subprocess.run(
        [sys.executable, "-m", "pyflakes", *files],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300,
        env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
    )
    return proc.stdout


def resolveBase(base: str) -> str | None:
    proc = subprocess.run(
        ["git", "merge-base", "HEAD", base], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def diffText(base_sha: str) -> str:
    proc = subprocess.run(
        ["git", "diff", "--unified=0", "--no-renames", f"{base_sha}...HEAD"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return proc.stdout


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="pyflakes 增量门（只查新增行 F401/F841）")
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args(argv)
    base_sha = resolveBase(args.base)
    if base_sha is None:
        print(f"增量门：基线 {args.base!r} 不可达（merge-base 失败）", file=sys.stderr)
        return 2
    added = parseAddedLines(diffText(base_sha))
    files = changedPyFiles(added)
    if not files:
        print("增量门：无改动 .py 文件，跳过")
        return 0
    violations = findNewViolations(runPyflakes(files), added)
    if violations:
        print("新增行引入 F401/F841（未用导入/未用局部变量）：", file=sys.stderr)
        for item in violations:
            print("  - " + item, file=sys.stderr)
        return 1
    print(f"增量门 OK：{len(files)} 个改动文件无新增 F401/F841")
    return 0


if __name__ == "__main__":
    sys.exit(main())
