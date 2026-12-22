"""§4.4 单源守卫：github_push 与注册表共享同一 Skill / SkillResult 类对象。

修复前同符号多份 exec 产物导致 ``isinstance(create_github_push_skill(), Skill)``
为 False；收口后 Skill/SkillResult 唯一定义在 ``neurova.skills.models``。
"""

import inspect
import sys

from neurova.skills import runtime as runtime_mod
from neurova.skills.builtin.github_push import skill as github_push_module
from neurova.skills.models import Skill, SkillResult


def testGitHubPushSkillIsCanonicalSkill():
    """github_push 的产物必须是唯一 Skill 模型的实例。"""
    from neurova.skills.builtin.github_push.skill import create_github_push_skill

    instance = create_github_push_skill()
    assert isinstance(instance, Skill), (
        "github_push 继承了另一份同名 Skill 类：注册表 isinstance 分支会静默走错路"
    )


def testSkillSymbolsSharedWithSingleSource():
    """Skill / SkillResult 两个符号必须与定义模块同一对象。"""
    assert github_push_module.Skill is Skill
    assert github_push_module.SkillResult is SkillResult
    assert runtime_mod.Skill is Skill
    assert runtime_mod.SkillResult is SkillResult


def testNoSecondExecOfSkillSystem():
    """禁止再用 spec_from_file_location 自取第二份符号（防回流源级守卫）。"""
    src = inspect.getsource(github_push_module)
    assert "spec_from_file_location" not in src, (
        "github_push/skill.py 不得反射加载技能模块——唯一入口已是 neurova.skills"
    )
    assert "neurova.skill_system_module" not in sys.modules, (
        "不应存在 skill_system 的第二次 exec 缓存键"
    )
