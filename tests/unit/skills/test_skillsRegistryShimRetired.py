# -*- coding: utf-8 -*-
"""skills.registry 兼容垫片退役守卫（审计 2026-12-03 D-04）。

ADR 0011 后 `neurova/skills/registry.py` 只是 `skill_system.SkillRegistry`
的 re-export 垫片 + 两个零消费遗留 dataclass（HookRegistration /
ControlCommandRegistration）。生产零导入，消费方只剩测试的旧导入路径。
处置：删除垫片与两个 dataclass，测试改从 `neurova.skill_system` 取规范类。
"""

import importlib
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[3] / "neurova" / "skills" / "registry.py"


def testShimNotImportable():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.skills.registry")


def testShimFileRemoved():
    assert not MODULE.is_file(), "skills/registry.py 垫片仍在仓里"
