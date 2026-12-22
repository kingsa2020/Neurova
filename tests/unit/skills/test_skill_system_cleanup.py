"""§4.4 单源收口守卫：运行时载体与 compat 退役、结果类唯一、死代码清理。"""

import importlib
from pathlib import Path

import pytest


def test_runtime_carrier_lives_in_skills_package():
    """规范运行时实现载体在 ``neurova/skills/runtime.py``，旧 skill_system 包已退役。"""
    from neurova.skills import runtime as runtime_module
    from neurova.skills.runtime import get_skill_registry

    assert callable(get_skill_registry), "get_skill_registry 装配链断裂"
    carrier = Path(runtime_module.__file__).resolve()
    assert (carrier.parent.name, carrier.name) == ("skills", "runtime.py"), (
        f"运行时载体落点不对：{carrier}"
    )
    assert not (Path(__file__).resolve().parents[3] / "neurova" / "skill_system").exists()


def test_skillResultIsSingleClassAcrossLayers():
    """运行层、executor 层、事件返回共用一个 SkillResult（data/output 为同一存储）。"""
    from neurova.skills.executor import SkillResult as ExecutorSkillResult
    from neurova.skills.models import SkillResult
    from neurova.skills.runtime import SkillResult as RuntimeSkillResult

    assert ExecutorSkillResult is SkillResult
    assert RuntimeSkillResult is SkillResult
    result = SkillResult(success=True, output="x")
    assert result.data == "x" and result.output == "x"


def test_legacy_compat_retired_and_tool_schema_replaces_it():
    """旧 compat 子模块退役；schema 转换职能归 ``skills.tool_schema``。"""
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.skill_system.compat")

    from neurova.skills.models import Skill, SkillSource
    from neurova.skills.tool_schema import skillToToolSchema

    skill = Skill(
        id="test_skill",
        name="Test Skill",
        description="A test skill",
        source=SkillSource.BUILTIN,
    )
    schema = skillToToolSchema(skill)
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "Test Skill"
    assert schema["function"]["description"] == "A test skill"
    assert "parameters" in schema["function"]


def test_pool_service_py_file_removed():
    """A10.1: neurova/skills/pool_service.py 死代码应被删除。"""
    pool_service_py = Path(__file__).parent.parent.parent.parent / "neurova" / "skills" / "pool_service.py"
    assert not pool_service_py.exists(), (
        f"死代码文件 {pool_service_py} 仍存在，应删除（零调用方）"
    )
