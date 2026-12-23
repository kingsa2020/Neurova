# -*- coding: utf-8 -*-
"""Core F-30：路径边界判据单源（core.safe_paths.isPathWithin）。

根因：`path_guard`/`protected_paths`/`FilePathGuardian`/`firewall` 四套实现
各自回答"是否在根内"，段边界/分隔符/大小写口径分叉。收口后所有 containment
判定必须委托 `isPathWithin`，只保留组件级 no-follow 与 realpath 规约两种互补能力。
"""
from __future__ import annotations

import ast
from pathlib import Path

from neurova.core.safe_paths import isPathWithin
from neurova.security.path_guard import PathGuardError, assertWithinRoots
from neurova.security.protected_paths import _isUnder
from neurova.security.tool_guard import FilePathGuardian

REPO = Path(__file__).resolve().parents[3]


class TestSingleSourceContainment:
    def testPathGuardUsesSharedPrimitive(self, tmp_path):
        root = tmp_path / "root"
        outside = tmp_path / "root2"
        root.mkdir()
        outside.mkdir()
        assert isPathWithin(outside, root) is False
        assert isPathWithin(root / "child", root) is True
        assert _isUnder(str(root / "child"), str(root)) is True
        assert _isUnder(str(outside), str(root)) is False
        assert FilePathGuardian._isUnderProtected(str(root / "x"), str(root)) is True
        with pytest_raises(PathGuardError):
            assertWithinRoots(str(outside), [str(root)])

    def testNoLocalContainmentImplementationRemains(self):
        """四个模块不得再内联 startswith 段前缀 containment。"""
        targets = {
            "neurova/security/path_guard.py": "assertWithinRoots",
            "neurova/security/protected_paths.py": "_isUnder",
            "neurova/core/firewall.py": "check_file_access",
        }
        for rel, fnName in targets.items():
            tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
            fn = next(
                (n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fnName),
                None,
            )
            assert fn is not None, f"{rel} 缺少 {fnName}"
            src = ast.unparse(fn)
            assert "isPathWithin" in src, f"{rel}::{fnName} 未委托 isPathWithin"

    def testPathSectionBoundaryAndCaseSemantics(self):
        assert isPathWithin("/rootfs/x", "/root") is False
        assert isPathWithin("/rooted/x", "/root") is False
        assert isPathWithin("/root/", "/root") is True
        assert isPathWithin("/root\\x", "/root") is True
        assert isPathWithin("C:\\Data\\x", "c:/data") is True


class pytest_raises:
    def __init__(self, exc):
        self.exc = exc

    def __enter__(self):
        return self

    def __exit__(self, excType, exc, tb):
        if excType is None:
            raise AssertionError(f"expected {self.exc.__name__}")
        return issubclass(excType, self.exc)
