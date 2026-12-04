# -*- coding: utf-8 -*-
"""core.file_utils 退役守卫（审计 2026-12-03 D-03）。

file_utils 是旧 `storage/` 根族的文件元数据工具；生产代码零引用
（唯一提及是 `files_api.py` 的注释，说明存储根已收口到 data 族），
消费方只剩两份测试。处置：模块与专测整体退役；S5 里混装的
app_settings 原子性测试保留（与本模块无关）。
"""

import importlib
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[3] / "neurova" / "core" / "file_utils.py"


def testModuleNotImportable():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.core.file_utils")


def testModuleFileRemoved():
    assert not MODULE.is_file(), (
        "file_utils.py 仍在仓里——生产零引用，旧 storage 根族的孤儿工具"
    )
