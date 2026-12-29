# -*- coding: utf-8 -*-
"""R02：工具治理层类常量只能定义一次且取值保持不变。"""
from __future__ import annotations

import ast
from pathlib import Path

from neurova.tool_layers import tool_governance
from neurova.tool_layers.tool_governance import ToolGovernanceMixin


EXPECTED = {
    "_FINAL_RECHECK_FILE_TOOLS": frozenset({"file_write", "file_create", "file_edit", "file_delete"}),
    "_FINAL_RECHECK_EXEC_TOOLS": frozenset({"exec_command", "computer_shell"}),
    "_FINAL_RECHECK_SSH_TOOLS": frozenset({"computer_ssh_exec"}),
}


def testGovernanceClassConstantsDefinedExactlyOnce():
    tree = ast.parse(Path(tool_governance.__file__).read_text(encoding="utf-8"))
    cls = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ToolGovernanceMixin"
    )
    counts = {name: 0 for name in EXPECTED}
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id in counts:
                    counts[target.id] += 1
    duplicate = {name: count for name, count in counts.items() if count != 1}
    assert not duplicate, f"治理类常量应各定义一次，实际重复/缺失 {duplicate}"


def testGovernanceClassConstantsKeepValues():
    for name, expected in EXPECTED.items():
        assert getattr(ToolGovernanceMixin, name) == expected
