# -*- coding: utf-8 -*-
"""明文口令防回归守卫：测试与脚本源码不得固化登录口令候选或字面量。"""
from __future__ import annotations

import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
_PASSWORD_NAME = re.compile(r"passwords?$", re.I)


def _pythonFiles(relative: str):
    base = REPO_ROOT / relative
    return sorted(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)


def _stringConstants(node):
    if not isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return []
    return [
        item.value
        for item in node.elts
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    ]


def testNoHardcodedPasswordCandidateLists():
    offenders = []
    for path in _pythonFiles("tests") + _pythonFiles("scripts"):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if not any(
                isinstance(target, ast.Name) and _PASSWORD_NAME.search(target.id)
                for target in targets
            ):
                continue
            if len(_stringConstants(node.value)) >= 2:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}")
    assert offenders == [], f"发现硬编码登录口令候选列表：{offenders}"


def testScriptsHaveNoLiteralLoginPasswords():
    offenders = []
    for path in _pythonFiles("scripts"):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                keys = [k.value if isinstance(k, ast.Constant) else None for k in node.keys]
                if "password" not in keys:
                    continue
                for key, value in zip(node.keys, node.values):
                    if (
                        isinstance(key, ast.Constant)
                        and key.value == "password"
                        and isinstance(value, ast.Constant)
                        and isinstance(value.value, str)
                        and value.value
                    ):
                        offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}")
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                if name.split(".")[-1] in ("authenticate_user", "login"):
                    if any(
                        isinstance(arg, ast.Constant)
                        and isinstance(arg.value, str)
                        and arg.value not in ("admin",)
                        for arg in node.args
                    ):
                        offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}")
    assert offenders == [], f"脚本中仍有字面量登录口令：{offenders}"