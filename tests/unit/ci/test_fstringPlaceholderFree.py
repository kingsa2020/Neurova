# -*- coding: utf-8 -*-
"""无占位 f-string 清零守卫（批次 5 T4 第二批）。

以 AST 完整扫描 neurova/：任何 JoinedStr 若无 FormattedValue 结点即为
"误导性 f 前缀"（人工以为有插值、实为纯串），整类红灯。
豁免须在守卫里留痕并说明理由，禁止把抑制当默认。
"""

import ast
import pytest
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TARGET = PROJECT_ROOT / "neurova"


def _has_interpolation(node: ast.JoinedStr, segment: str) -> bool:
    """是否有插值：FormattedValue 存在，或原文本带 `=` 调试自省语法。

    `f"{x=}"` 表达式为空、仅回显文本 `x=`——AST 同样没有 FormattedValue。
    判据用原文本（`segment`）：以 `f"`/`f'` 开头且内文出现 `=` 才算调试语法；
    否则无 FormattedValue 即"误导性 f 前缀"，去前缀即可。

    注意格式规范子 JoinedStr：`f"{x:.1%}"` 的格式段 `:.1%` 本身也是个
    JoinedStr（col 指向冒号处），段文本不以 f" 开头，不算独立 f-string。
    本守卫只对真正写在源文本里带 f 前缀的外层 JoinedStr 判（段文本
    以 `f"`/`f'` 开头者才计），格式规范子树直接放行——它随宿主
    FormattedValue 一起存在，pyflakes 亦不会单独报它。
    """
    if any(isinstance(v, ast.FormattedValue) for v in node.values):
        return True
    return segment[:2].lower() in ('f"', "f'") and "=" in segment


def _fstring_hits(root: Path) -> list[str]:
    hits = []
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                segment = ast.get_source_segment(source, node) or ""
                # 只判带 f 前缀的外层 JoinedStr：格式规范子树（段文本以冒号
                # 起头）不以 f 开头，且宿主已有 FormattedValue，不重复计数。
                if segment[:2].lower() not in ('f"', "f'"):
                    continue
                if not _has_interpolation(node, segment):
                    hits.append(f"{path.relative_to(PROJECT_ROOT).as_posix()}:{node.lineno}")
    return hits


def testNoPlaceholderFreeFStrings():
    hits = _fstring_hits(TARGET)
    assert hits == [], f"无占位 f-string 残留（去 f 前缀即可）:\n" + "\n".join(hits[:20])


@pytest.mark.timeout(20)
def testPyflakesReportsNoMissingPlaceholder():
    out = subprocess.run(
        [sys.executable, "-m", "pyflakes", "neurova"],
        cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=15, env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
    )
    leftovers = [l for l in out.stdout.splitlines() if "missing placeholders" in l]
    assert leftovers == [], "pyflakes 仍报 f-string 无占位:\n" + "\n".join(leftovers[:20])
