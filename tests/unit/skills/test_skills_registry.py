"""SkillRegistry 注册基础行为测试（对齐 class A）。

原测试面向已废弃的 class B SkillRegistry（单例/hooks/control commands）。
ADR 0011 收口后，本文件只保留规范实现（neurova.skill_system.SkillRegistry）
的注册基础行为；旧垫片 neurova.skills.registry 及其两个零消费 dataclass 已随
2026-12-03 审计 D-04 整体退役。
"""

from threading import Thread

from neurova.skills.runtime import SkillRegistry
from neurova.skills.models import SkillManifest

# --- HookRegistration / ControlCommandRegistration dataclass ---

# --- SkillRegistry 基础行为（class A） ---

class TestSkillRegistryBasic:
    def _make_reg(self):
        return SkillRegistry()

    def test_register_and_get(self):
        reg = self._make_reg()
        m = SkillManifest(id="s", name="My Skill", version="1.0.0", description="d")
        assert reg.register_skill(m, None) is True
        assert reg.get_skill("My Skill") is not None

    def test_has_skill_both_key_domains(self):
        """name 与台账 id 都能定位（ADR 0017 键值域统一）。

        原名 `test_has_skill_uses_name`，断言 `has_skill("s") is False` ——
        钉的正是"只认 name"这个让进化侧取键全灭的旧契约。
        """
        reg = self._make_reg()
        m = SkillManifest(id="s", name="My Skill", version="1.0.0", description="d")
        reg.register_skill(m, None)
        assert reg.has_skill("My Skill") is True
        assert reg.has_skill("s") is True
        assert reg.has_skill("absent") is False

    def test_unregister(self):
        reg = self._make_reg()
        m = SkillManifest(id="s", name="My Skill", version="1.0.0", description="d")
        reg.register_skill(m, None)
        reg.unregister("My Skill")
        assert reg.has_skill("My Skill") is False

    def test_list_skills(self):
        reg = self._make_reg()
        m = SkillManifest(id="s", name="My Skill", version="1.0.0", description="d")
        reg.register_skill(m, None)
        infos = reg.list_skills()
        assert len(infos) == 1
        assert infos[0].name == "My Skill"

    def test_thread_safety_concurrent_register(self):
        reg = self._make_reg()
        errors = []

        def worker(i):
            try:
                m = SkillManifest(id=f"s{i}", name=f"Skill {i}", version="1.0.0", description="d")
                reg.register_skill(m, None)
            except Exception as e:  # pragma: no cover - 不应发生
                errors.append(e)

        threads = [Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert len(reg.get_skill_names()) == 10
