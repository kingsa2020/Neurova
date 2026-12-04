# -*- coding: utf-8 -*-
"""死模块退役守卫（审计 2026-12-03 D-05 / D-06）。

- `neurova.analytics` 包（models.py + __init__.py）：生产零引用，唯一消费
  是专测；统计分析真面在 `neurova.api.endpoints.analytics`，不需要这份
  纯数据容器。
- `neurova.knowledge.config`：KnowledgeBaseConfig / FlowKBConfig 与四个
  配置函数生产零引用，唯一消费是主目录落点的行为测试。
"""

import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "moduleName",
    ["neurova.analytics", "neurova.analytics.models", "neurova.knowledge.config"],
)
def testRetiredModulesAreAbsent(moduleName):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(moduleName)


def testSourceFilesAreRemoved():
    assert not (ROOT / "neurova" / "analytics").exists(), "analytics 包目录仍在——死包未删净"
    assert not (ROOT / "neurova" / "knowledge" / "config.py").is_file(), "knowledge/config.py 仍在仓里"
