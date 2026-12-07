# -*- coding: utf-8 -*-
"""builtin_tools 参数 schema 迁出契约（T6 第二刀）。

- `BUILTIN_SCHEMAS` 只在 `builtin_tool_schema_catalog` 定义一份；
- `builtin_tools._BUILTIN_SCHEMAS` 是**同一对象**的再导出——运行期 runtime 声明
  就地写入对两边同时生效，不出现两份表；
- catalog 不反向 import builtin_tools（无环）。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _dictAssignments(relPath: str, name: str) -> int:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    n = 0
    for node in tree.body:
        if isinstance(node, ast.Assign):
            n += sum(1 for t in node.targets if isinstance(t, ast.Name) and t.id == name)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            n += int(node.target.id == name)
    return n


def testSchemaDictHasSingleDefinition():
    assert _dictAssignments("neurova/builtin_tool_schema_catalog.py", "BUILTIN_SCHEMAS") == 1, (
        "schema 字典必须只在 catalog 模块有一处定义"
    )
    assert _dictAssignments("neurova/builtin_tools.py", "BUILTIN_SCHEMAS") == 0
    assert _dictAssignments("neurova/builtin_tools.py", "_BUILTIN_SCHEMAS") == 0, (
        "builtin_tools 只许再导出，不许出现第二份字典字面量"
    )


def testReExportIsSameObject():
    from neurova import builtin_tool_schema_catalog as catalog
    from neurova import builtin_tools

    assert builtin_tools._BUILTIN_SCHEMAS is catalog.BUILTIN_SCHEMAS, (
        "两处绑定的必须是同一对象，否则 runtime 声明只写进其中一份"
    )


def testRuntimeEnrichmentReachesSharedObject():
    """runtime 声明在 builtin_tools 导入期就地写入，catalog 读到的必须是同一份。"""
    from neurova import builtin_tool_schema_catalog as catalog
    from neurova import builtin_tools

    entry = builtin_tools._BUILTIN_SCHEMAS.get("file_write") or {}
    assert "runtime" in entry, "file_write 的 runtime 声明没有落到事实源上"
    assert catalog.BUILTIN_SCHEMAS["file_write"]["runtime"]["default_timeout_ms"] == 60000


def testCatalogDoesNotImportBuiltinTools():
    tree = ast.parse((ROOT / "neurova/builtin_tool_schema_catalog.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert node.module != "neurova.builtin_tools", "catalog 反向依赖 builtin_tools 会成环"
        if isinstance(node, ast.Import):
            assert all(a.name != "neurova.builtin_tools" for a in node.names)
