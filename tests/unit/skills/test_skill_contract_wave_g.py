"""Wave G：技能契约归一（SkillCore + resolve_skill_identity 单源）

立项动机（历史）：三套技能模型曾并存，身份字段各异（skill_id/id/name），全库以三跳
getattr 链缝合且消费方链序互相矛盾。§4.4 收口后唯一模型为 ``skills.models.Skill``，
旧 ``skill_system`` / 记忆层影子 ``Skill`` 已退役，身份解析仍保持单源。

纪律：
- resolve_skill_identity 单源，规范次序 skill_id → id → name → fallback
  （与记账面 post_execute/funnel 对齐——API 显示向账本看齐）；
- register() 注册即归一化（canonicalize：无 skill_id 的运行时对象补写），
  下游单跳命中；已有 skill_id 永不覆写；
- 三跳链只允许活在 skill_contract 内：静态守卫测试扫全库。
"""

import inspect
import re
from pathlib import Path

import pytest

from neurova.skills.skill_contract import SkillCore, canonicalize_skill_identity, resolve_skill_identity

NEUROVA_PKG = Path(__file__).resolve().parents[3] / "neurova"

# 规范次序：skill_id → id → name → fallback


def test_resolver_precedence_skill_id_first():
    class _Both:
        skill_id = "ledger-id"
        id = "display-id"
        name = "tool-name"

    assert resolve_skill_identity(_Both()) == "ledger-id"


def test_resolver_id_then_name():
    from neurova.skills.models import Skill, SkillSource

    m = Skill(id="m1", name="m1-name", source=SkillSource.LOCAL)
    assert resolve_skill_identity(m) == "m1"

    class _NameOnly:
        name = "runtime-skill"

    assert resolve_skill_identity(_NameOnly()) == "runtime-skill"


def test_resolver_dict_and_legacy_tuple_retired():
    assert resolve_skill_identity({"skill_id": "s1", "id": "x"}) == "s1"
    assert resolve_skill_identity({"id": "x1", "name": "n"}) == "x1"
    assert resolve_skill_identity({"name": "n1"}) == "n1"
    # 旧 class B 的 tuple 包装随 skill_system 退役，不再作为身份输入支持
    class _S:
        skill_id = "inner"

    assert resolve_skill_identity((_S(), Path("/x"))) == ""


def test_resolver_fallbacks_and_garbage():
    assert resolve_skill_identity(None, fallback="fb") == "fb"
    assert resolve_skill_identity("", fallback="fb") == "fb"
    assert resolve_skill_identity(123, fallback="fb") == "fb"  # 非字符串字段值不炸
    assert resolve_skill_identity(object(), fallback="") == ""
    # 空白串字段视同缺失
    class _Blank:
        skill_id = "  "
        id = ""
        name = "real"

    assert resolve_skill_identity(_Blank()) == "real"


# ── 三套模型 + pool 元数据全部符合 SkillCore ───────────────


def test_all_three_models_resolve_via_resolver():
    """模型/条目形态的取值全部经单源解析器归一（协议成员存在性另测）。

    原第三形态 SkillMetadata（skill_pool_manager 孤岛）2026-09-15 退役——
    以 pool 条目 dict 形态顶替样本位（skill_id 键分支覆盖不减弱）。
    """
    from neurova.skills.models import Skill as RuntimeSkill
    from neurova.skills.models import Skill, SkillSource

    cases = [
        (Skill(id="m", name="m", source=SkillSource.LOCAL), "m"),
        (RuntimeSkill(name="rt"), "rt"),
        ({"skill_id": "pm", "name": "pool-meta-dict"}, "pm"),
    ]
    for obj, expect in cases:
        assert resolve_skill_identity(obj) == expect


def test_runtime_checkable_protocol():
    class _Bad:
        pass

    assert not isinstance(_Bad(), SkillCore)


# ── G-2 注册边界单源化 ─────────────────────────────────────


def test_register_canonicalizes_skill_id():
    from neurova.skills.models import Skill as RuntimeSkill
    from neurova.skills.runtime import SkillRegistry

    reg = SkillRegistry()
    sk = RuntimeSkill(name="chat_mem")
    reg.register(sk)
    assert resolve_skill_identity(sk) == "chat_mem"
    assert getattr(sk, "skill_id", "") == "chat_mem", "register 后身份字段应已归一"


def test_register_never_overwrites_existing_skill_id():
    from neurova.skills.models import Skill as RuntimeSkill
    from neurova.skills.runtime import SkillRegistry

    reg = SkillRegistry()
    sk = RuntimeSkill(name="tool-key")
    sk.skill_id = "manifest-id"
    reg.register(sk)
    assert sk.skill_id == "manifest-id", "已有身份不得被注册面覆写"


def test_register_skill_manifest_path_also_canonicalized():
    """register_skill 兼容 API（manifest 形态）同样出口归一。"""
    from neurova.skills.runtime import SkillRegistry
    from neurova.skills.models import Skill, SkillSource

    reg = SkillRegistry()
    ok = reg.register_skill(Skill(id="via-manifest", name="via-manifest", source=SkillSource.LOCAL))
    assert ok is True
    stored = reg.skills["via-manifest"]
    assert getattr(stored, "skill_id", "") == "via-manifest"


# ── G-4 静态纪律：三跳链只活在契约模块 ─────────────────────

_CHAIN_RE = re.compile(r'getattr\(\s*\w+\s*,\s*"skill_id"[^)]*\)\s+or\s+getattr')


def test_no_identity_chains_outside_contract():
    offenders = []
    for py in NEUROVA_PKG.rglob("*.py"):
        if py.name == "skill_contract.py" or "__pycache__" in str(py):
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if _CHAIN_RE.search(line):
                offenders.append(f"{py.relative_to(NEUROVA_PKG)}:{n}")
    assert not offenders, f"身份三跳链必须收敛进 skill_contract，残留: {offenders}"


def test_consumers_use_resolver():
    """关键消费面接线检查（记账/漏斗/API/执行三处经 resolve_skill_identity）。"""
    from neurova.api.endpoints import skill as skill_ep
    from neurova.evolution import skill_recording
    from neurova.tool_layers import skill_tools

    for mod in (skill_recording, skill_tools, skill_ep):
        src = inspect.getsource(mod)
        assert "resolve_skill_identity" in src, f"{mod.__name__} 应改用单源解析器"
