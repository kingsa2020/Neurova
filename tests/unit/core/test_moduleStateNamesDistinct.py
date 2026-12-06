# -*- coding: utf-8 -*-
"""双生命周期枚举改名区分（T7 方案 A）。

审计 §5.4：`core/base_module.py`（8 值、对象状态机）与
`core/module_system.py`（7 值、服务启停）曾同名 `ModuleState`，
跨体系传状态会得到 AttributeError/ValueError。方案 A：正式名分开
（ObjectLifecycleState / ServiceLifecycleState），旧名保留为同对象别名，
并禁止同一模块同时导入两个正式名（防止再次混用）。
"""

import ast
from pathlib import Path

from neurova.core.base_module import (
    ModuleState as BaseAlias,
    ObjectLifecycleState,
)
from neurova.core.module_system import (
    ModuleState as ServiceAlias,
    ServiceLifecycleState,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def testCanonicalNamesAreDistinct():
    assert ObjectLifecycleState is not ServiceLifecycleState
    assert len(ObjectLifecycleState) == 8
    assert len(ServiceLifecycleState) == 7


def testLegacyAliasesPointToCanonical():
    assert BaseAlias is ObjectLifecycleState, "base_module.ModuleState 必须仍是同一对象"
    assert ServiceAlias is ServiceLifecycleState, "module_system.ModuleState 必须仍是同一对象"


def testNoModuleImportsBothCanonicalNames():
    offenders = []
    for path in Path("neurova").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        names = {
            a.name
            for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom)
            for a in n.names
            if a.name in ("ObjectLifecycleState", "ServiceLifecycleState")
        }
        if names == {"ObjectLifecycleState", "ServiceLifecycleState"}:
            offenders.append(path.as_posix())
    assert offenders == [], f"同一模块同时导入两个生命周期体系: {offenders}"
