# -*- coding: utf-8 -*-
"""内置工具 schema 领域拆分与尺寸契约。"""
import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def testFacadeUnderHardCap():
    source = PROJECT_ROOT / "neurova/builtin_tools.py"
    assert len(source.read_text(encoding="utf-8").splitlines()) <= 3000


def testComputerBrowserSchemasOwnedByDedicatedModule():
    from neurova import builtin_tool_schemas
    from neurova import builtin_tools

    assert builtin_tools._BUILTIN_SCHEMAS["computer_screenshot"] is (
        builtin_tool_schemas.COMPUTER_SCHEMAS["computer_screenshot"]
    )
    assert builtin_tools._BUILTIN_SCHEMAS["browser_navigate"] is (
        builtin_tool_schemas.BROWSER_SCHEMAS["browser_navigate"]
    )
    names = list(builtin_tools._BUILTIN_SCHEMAS)
    assert names.index("computer_screenshot") < names.index("browser_navigate")
    assert names.index("browser_navigate") < names.index("bilibili_search")


def testSchemaModuleHasNoRepositoryImports():
    source = PROJECT_ROOT / "neurova/builtin_tool_schemas.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(not alias.name.startswith("neurova.") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("neurova.")
