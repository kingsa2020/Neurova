"""§4.4 收口后的技能符号单源契约。

旧 ``neurova.skill_system`` 包已整包退役；符号归属：
- ``Skill`` / ``SkillStatus`` / ``SkillResult`` → ``neurova.skills.models``
- ``SkillEvent`` → ``neurova.skills.events``
- ``SkillRegistry`` / 工厂函数 → ``neurova.skills.runtime``
- 门面 ``neurova.skills`` 只保留被生产经门面取用的两个工厂名。
"""

import ast
import importlib
from pathlib import Path

import pytest

from tests.ast_scan import parseSource


def test_legacy_skill_system_package_is_not_importable():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.skill_system")
    init_path = Path(__file__).resolve().parents[3] / "neurova" / "skill_system" / "__init__.py"
    assert not init_path.exists(), "旧 skill_system 包仍有文件残留"


def test_factories_resolve_from_canonical_runtime_and_facade():
    from neurova.skills import runtime as runtime_mod
    from neurova.skills import get_skill_registry as facade_registry
    from neurova.skills import create_default_skills as facade_factory

    assert runtime_mod.get_skill_registry is facade_registry
    assert runtime_mod.create_default_skills is facade_factory
    registry = facade_factory()
    from neurova.skills.runtime import SkillRegistry

    assert isinstance(registry, SkillRegistry)
    assert hasattr(registry, "register_event_callback")


def test_skill_model_and_event_live_at_their_single_source():
    from neurova.skills.events import SkillEvent
    from neurova.skills.models import Skill

    assert hasattr(Skill, "get_info")
    assert hasattr(Skill, "execute")
    assert not hasattr(Skill, "add_event_handler"), "skill→registry 事件桥已退役"
    instance = Skill("probe_skill")
    assert instance.name == "probe_skill"
    assert hasattr(SkillEvent, "POST_EXECUTE")


def test_skills_facade_is_static_reexport_only():
    init_path = Path(__file__).resolve().parents[3] / "neurova" / "skills" / "__init__.py"
    tree = parseSource(init_path.read_text(encoding="utf-8"))
    defined = sorted(
        node.name
        for node in tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    )
    assert not defined, f"门面不得自带定义（只允许 re-export）：{defined}"


def test_registry_symbol_single_identity():
    from neurova.skills.runtime import SkillRegistry

    assert SkillRegistry is importlib.import_module("neurova.skills.runtime").SkillRegistry
