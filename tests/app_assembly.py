# -*- coding: utf-8 -*-
"""App 装配面源码的读取单点（判据侧唯一入口）。

`create_app()` 的装配体自 2026-12 起分布在 `neurova/api/app.py` 与
`neurova/api/app_registry.py`（/metrics 端点、lifespan 扫描、索引采集等
迁出）。判据要断的是「某段接线存在于装配面」——把文件名写死在某一格，
拆分一次就红一片（本轮实测 5 档同因）。新增装配模块时只改这里的
`ASSEMBLY_MODULES` 一处。
"""
from __future__ import annotations

import ast
import io
from pathlib import Path
from typing import List, Tuple

from tests.ast_scan import parseSource

PROJECT_ROOT = Path(__file__).resolve().parents[1]

#: `create_app()` 装配体的全部落点（有序：入口 → 注册表 → 生命周期）。
ASSEMBLY_MODULES: Tuple[str, ...] = (
    "neurova/api/app.py",
    "neurova/api/app_registry.py",
    "neurova/api/app_lifecycle.py",
)


def assemblySources() -> List[Tuple[str, str]]:
    """[(相对路径, 源码)]，路径顺序即装配阅读顺序。"""
    return [
        (rel, io.open(PROJECT_ROOT / rel, encoding="utf-8").read())
        for rel in ASSEMBLY_MODULES
    ]


def assemblySource() -> str:
    """装配面各模块源码的拼接（做「某段接线存在」的成员断言用）。"""
    return "\n".join(src for _, src in assemblySources())


def assemblyTrees() -> List[Tuple[str, ast.Module]]:
    """[(相对路径, AST)]（做「真调用」的结构断言用）。"""
    return [(rel, parseSource(src)) for rel, src in assemblySources()]
