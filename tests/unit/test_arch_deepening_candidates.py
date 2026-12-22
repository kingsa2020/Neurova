"""
TDD 测试:架构深化候选实现验证

垂直切片顺序(风险递增):
- 候选 3: 静默 except → logger.exception(3 处)
- 候选 2: _unpack_skill helper 提取
- 候选 1: SkillRegistryProtocol 统一双实现
- 候选 4: 流式/非流式分支统一(暂不实现,需先补齐流式测试覆盖)

TDD 原则: 一次一个测试 → 一次一个实现 → 重复。
源码扫描测试用 re.sub 去除注释避免假阳性。
"""

import re
from unittest.mock import MagicMock

import pytest
from tests.repo_paths import repo_str



# ──────────────────────────────────────────────────────────────────
# 候选 3: 静默 except → logger.exception
# ──────────────────────────────────────────────────────────────────

class TestSilentExceptReplacedWithLoggerException:
    """候选 3: 关键路径 except 应使用 logger.exception 输出完整 traceback。

    根因(V2-1 教训): orchestrator.py:760 用 `logger.warning("...: %s", e)`
    只记录异常消息字符串,不记录 traceback。当 SkillRegistry.skills
    抛 AttributeError 时,日志只显示 'SkillRegistry' object has no
    attribute 'skills',无法定位具体调用栈。

    修复: 替换为 logger.exception("..."),自动输出 traceback。
    等价于 logger.error(..., exc_info=True)。

    范围:
    - orchestrator.py:725 (ToolRouter 工具加载)
    - orchestrator.py:760 (SkillRegistry 工具加载)
    - chat_pipeline.py:571 (NL 工具合成)
    - base.py:199 已使用 exc_info=True,无需改
    """

    def test_orchestrator_toolrouter_except_uses_logger_exception(self):
        """orchestrator.py 的 ToolRouter 工具加载 except 应使用 logger.exception。"""
        src = open(
            repo_str("neurova/context/orchestrator_tools.py"),
            encoding="utf-8",
        ).read()
        # 去除注释避免假阳性
        src_no_comments = re.sub(r'#.*', '', src)
        # 查找 'logger.warning' + '从 ToolRouter 获取工具列表失败' 的组合
        # 修复后应改为 logger.exception
        assert not re.search(
            r'logger\.warning\s*\(\s*["\']从 ToolRouter 获取工具列表失败',
            src_no_comments
        ), (
            "orchestrator.py 的 ToolRouter except 仍用 logger.warning,"
            "应改为 logger.exception 以输出完整 traceback。"
            "logger.warning('...: %s', e) 只记录消息字符串,"
            "logger.exception('...') 自动输出 traceback。"
        )
        # 应存在 logger.exception 调用
        assert re.search(
            r'logger\.exception\s*\(\s*["\']从 ToolRouter 获取工具列表失败',
            src_no_comments
        ), "修复后应存在 logger.exception('从 ToolRouter 获取工具列表失败...') 调用"

    def test_orchestrator_skillregistry_except_uses_logger_exception(self):
        """orchestrator.py 的 SkillRegistry 工具加载 except 应使用 logger.exception。"""
        src = open(
            repo_str("neurova/context/orchestrator_tools.py"),
            encoding="utf-8",
        ).read()
        src_no_comments = re.sub(r'#.*', '', src)
        assert not re.search(
            r'logger\.warning\s*\(\s*["\']从 SkillRegistry 获取工具失败',
            src_no_comments
        ), (
            "orchestrator.py 的 SkillRegistry except 仍用 logger.warning,"
            "应改为 logger.exception。这是 V2-1 静默失败的直接根因——"
            "AttributeError 的 traceback 被丢失,导致调试困难。"
        )
        assert re.search(
            r'logger\.exception\s*\(\s*["\']从 SkillRegistry 获取工具失败',
            src_no_comments
        )

    def test_chat_pipeline_nl_synthesis_except_uses_logger_exception(self):
        """chat_pipeline.py 的 NL 工具合成 except 应使用 logger.exception。"""
        src = open(
            repo_str("neurova/agent/chat_tooling.py"),
            encoding="utf-8",
        ).read()
        src_no_comments = re.sub(r'#.*', '', src)
        assert not re.search(
            r'logger\.warning\s*\(\s*["\']NL工具合成检查失败',
            src_no_comments
        ), (
            "chat_pipeline.py 的 NL 工具合成 except 仍用 logger.warning,"
            "应改为 logger.exception 以输出完整 traceback。"
        )
        assert re.search(
            r'logger\.exception\s*\(\s*["\']NL工具合成检查失败',
            src_no_comments
        )


# ──────────────────────────────────────────────────────────────────
# 候选 2: tuple 解包适配退役 → 统一 Skill 模型直通
# ──────────────────────────────────────────────────────────────────

from neurova.skills.models import Skill


class TestUnpackAdapterRetired:
    """§4.4 收口：class B 的 tuple 包装随 skill_system 退役，不再需要解包 helper。"""

    def test_unpack_skill_adapter_is_gone(self):
        from neurova.tool_layers.tool_router import ToolRouter

        assert not hasattr(ToolRouter, "_unpack_skill"), (
            "旧 tuple 解包 helper 仍在——技能模型统一后直接消费 Skill 对象"
        )

    def test_compat_namespace_is_not_importable(self):
        import importlib

        import pytest

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("neurova.skill_system.compat")

    def test_tool_router_reads_unified_skill_directly(self):
        from neurova.skills.runtime import SkillRegistry
        from neurova.tool_layers.tool_router import ToolRouter

        registry = SkillRegistry()
        skill = Skill(id="weather", name="weather", description="天气", parameters={"q": {"type": "string"}})
        registry.register(skill)
        router = ToolRouter()
        router.set_skill_manager(registry)
        tools = router._discover_skill_tools()
        assert tools["weather"].description == "天气"
        assert tools["weather"].parameters == {"q": {"type": "string"}}


# ──────────────────────────────────────────────────────────────────
# 候选 1: SkillRegistryProtocol 统一双实现
# ──────────────────────────────────────────────────────────────────

class TestSkillRegistryProtocol:
    """候选 1: 定义 SkillRegistryProtocol 统一两类 SkillRegistry 实现。

    根因(V2-1/V2-2/V2-5/V2-7 同根): 类 A (neurova/skill_system.py)
    和类 B (neurova/skills/registry.py) API 完全不兼容,但调用方混用。

    修复: 定义 typing.Protocol,显式声明统一接口。两个实现都满足 Protocol。
    调用方依赖 Protocol 而非具体类,编译期可检查 API 一致性。

    接口(seam):
        - skills: Dict[str, Skill]  (类 A 已有 property,类 B 需解包)
        - register(skill: Skill) -> bool  (类 A 已有,类 B 需兼容)
        - register_skill(manifest, path=None) -> bool  (类 B 已有,类 A 已加兼容)
        - list_skills() -> List[Any]  (类 A 已有,类 B 需兼容)
        - execute_skill(name, args) -> Any  (两者都有)
    """

    def test_protocol_defined_in_skill_runtime(self):
        """neurova/skills/runtime.py 应定义 SkillRegistryProtocol。"""
        src = open(
            repo_str("neurova/skills/runtime.py"),
            encoding="utf-8",
        ).read()
        src_no_comments = re.sub(r'#.*', '', src)
        assert "SkillRegistryProtocol" in src_no_comments, (
            "runtime.py 应定义 SkillRegistryProtocol (typing.Protocol),"
            "显式声明唯一运行时注册表接口。"
        )
        # 应使用 typing.Protocol 或 runtime_checkable
        assert "Protocol" in src_no_comments, (
            "SkillRegistryProtocol 应基于 typing.Protocol。"
        )

    def test_protocol_declares_skills_attribute(self):
        """Protocol 应声明 skills: Dict[str, Skill] 接口。"""
        src = open(
            repo_str("neurova/skills/runtime.py"),
            encoding="utf-8",
        ).read()
        src_no_comments = re.sub(r'#.*', '', src)
        # 提取 Protocol 类定义
        match = re.search(
            r'class\s+SkillRegistryProtocol[^:]*:.*?(?=\nclass\s|\ndef\s|\Z)',
            src_no_comments,
            re.DOTALL
        )
        assert match, "未找到 SkillRegistryProtocol 类定义"
        protocol_body = match.group(0)
        assert "skills" in protocol_body, (
            "SkillRegistryProtocol 应声明 skills 接口(Dict[str, Skill])。"
        )

    def test_protocol_declares_register_and_register_skill(self):
        """Protocol 应声明 register 和 register_skill 两个方法接口。"""
        src = open(
            repo_str("neurova/skills/runtime.py"),
            encoding="utf-8",
        ).read()
        src_no_comments = re.sub(r'#.*', '', src)
        match = re.search(
            r'class\s+SkillRegistryProtocol[^:]*:.*?(?=\nclass\s|\ndef\s|\Z)',
            src_no_comments,
            re.DOTALL
        )
        assert match, "未找到 SkillRegistryProtocol 类定义"
        protocol_body = match.group(0)
        assert "register" in protocol_body, (
            "Protocol 应声明 register(skill: Skill) -> bool 接口。"
        )
        assert "register_skill" in protocol_body, (
            "Protocol 应声明 register_skill(manifest, path=None) -> bool 接口。"
        )

    def test_protocol_declares_list_skills_and_execute_skill(self):
        """Protocol 应声明 list_skills 和 execute_skill 接口。"""
        src = open(
            repo_str("neurova/skills/runtime.py"),
            encoding="utf-8",
        ).read()
        src_no_comments = re.sub(r'#.*', '', src)
        match = re.search(
            r'class\s+SkillRegistryProtocol[^:]*:.*?(?=\nclass\s|\ndef\s|\Z)',
            src_no_comments,
            re.DOTALL
        )
        assert match, "未找到 SkillRegistryProtocol 类定义"
        protocol_body = match.group(0)
        assert "list_skills" in protocol_body, (
            "Protocol 应声明 list_skills() -> List 接口。"
        )
        assert "execute_skill" in protocol_body, (
            "Protocol 应声明 execute_skill(name, args) 接口。"
        )

    def test_class_a_satisfies_protocol(self):
        """类 A SkillRegistry 应满足 SkillRegistryProtocol 接口。"""
        from neurova.skills.runtime import SkillRegistry as SkillRegistryClassA

        instance = SkillRegistryClassA.__new__(SkillRegistryClassA)
        instance._skills = {}
        # 验证所有 Protocol 方法都存在
        for method in ["skills", "register", "register_skill", "list_skills", "execute_skill"]:
            assert hasattr(instance, method) or hasattr(SkillRegistryClassA, method), (
                f"类 A SkillRegistry 应实现 Protocol 的 '{method}' 接口"
            )

    def test_protocol_exported_from_skill_runtime(self):
        """SkillRegistryProtocol 应从 neurova.skills.runtime 导出。"""
        from neurova.skills import runtime as runtime_mod

        assert "SkillRegistryProtocol" in runtime_mod.__all__
        assert runtime_mod.SkillRegistryProtocol is not None


# ──────────────────────────────────────────────────────────────────
# 候选 4: 流式/非流式分支统一 — 补齐流式测试覆盖(defer 完整统一)
# ──────────────────────────────────────────────────────────────────

class TestStreamBranchCoverage:
    """候选 4 前置: 补齐流式分支测试覆盖,为未来统一铺路。

    评估结论: 完整统一 stream/non-stream 分支被标记 Speculative,因为:
    1. 改变 predict_step 接口影响所有调用方(高风险)
    2. non-stream 分支有 reasoning 捕获 + auto-continue,stream 分支没有
    3. 强制统一可能引入新 latent bug

    决策: 先补齐流式分支行为测试,验证当前 V2-6 修复(await)确实工作。
    完整统一待流式测试覆盖完善后再执行。
    """

    @pytest.mark.asyncio
    async def test_stream_branch_extracts_content_events(self):
        """流式分支应只提取 content 事件的 data,跳过元数据事件。"""
        from neurova.agent.chat_pipeline import ChatPipeline

        # 构造 mock loop 返回 async iterator
        async def mock_predict_step(**kwargs):
            async def event_gen():
                yield {"type": "reasoning", "data": "思考中..."}
                yield {"type": "content", "data": "你好"}
                yield {"type": "tool_call", "data": {"name": "weather"}}
                yield {"type": "content", "data": "世界"}
                yield {"type": "tool_result", "data": {"result": "..."}}
                yield {"type": "done", "reply": "你好世界"}
            return event_gen()

        # 构造最小 ChatPipeline 实例(loop 是 property 来自 _agent.loop)
        pipeline = ChatPipeline.__new__(ChatPipeline)
        agent = MagicMock()
        agent.loop = MagicMock()
        agent.loop.predict_step = mock_predict_step
        pipeline._agent = agent

        # 构造 ChatContext
        from neurova.agent.chat_pipeline import ChatContext
        ctx = ChatContext(context=[], user_input="test")

        reply = await pipeline._call_loop_stream(ctx, None)

        # 验证: 只有 content 事件的 data 进入回复
        # reasoning/tool_call/tool_result 元数据应被跳过
        assert reply == "你好世界", (
            f"流式分支应只提取 content 事件,实际:{reply!r}。"
            "reasoning/tool_call/tool_result 元数据不应进入回复。"
        )

    @pytest.mark.asyncio
    async def test_stream_branch_done_event_fallback(self):
        """流式分支: 无 content 事件时,done 事件的 reply 作为兜底。"""
        from neurova.agent.chat_pipeline import ChatPipeline

        async def mock_predict_step(**kwargs):
            async def event_gen():
                yield {"type": "reasoning", "data": "思考中..."}
                yield {"type": "done", "reply": "兜底回复"}
            return event_gen()

        pipeline = ChatPipeline.__new__(ChatPipeline)
        agent = MagicMock()
        agent.loop = MagicMock()
        agent.loop.predict_step = mock_predict_step
        pipeline._agent = agent

        from neurova.agent.chat_pipeline import ChatContext
        ctx = ChatContext(context=[], user_input="test")

        reply = await pipeline._call_loop_stream(ctx, None)
        assert reply == "兜底回复", (
            f"无 content 事件时,done.reply 应作为兜底,实际:{reply!r}"
        )

    @pytest.mark.asyncio
    async def test_stream_branch_empty_when_no_content_no_done_reply(self):
        """流式分支: 无 content 且 done 无 reply 时,返回空字符串。"""
        from neurova.agent.chat_pipeline import ChatPipeline

        async def mock_predict_step(**kwargs):
            async def event_gen():
                yield {"type": "reasoning", "data": "思考中..."}
                yield {"type": "done"}
            return event_gen()

        pipeline = ChatPipeline.__new__(ChatPipeline)
        agent = MagicMock()
        agent.loop = MagicMock()
        agent.loop.predict_step = mock_predict_step
        pipeline._agent = agent

        from neurova.agent.chat_pipeline import ChatContext
        ctx = ChatContext(context=[], user_input="test")

        reply = await pipeline._call_loop_stream(ctx, None)
        assert reply == "", (
            f"无 content 且 done 无 reply 时应返回空字符串,实际:{reply!r}"
        )


class TestCandidate4DeferralDecision:
    """候选 4 推迟决策记录。

    完整统一 stream/non-stream 分支被评估为 Speculative,推迟执行。
    理由(基于架构审查):
    1. predict_step 接口变更影响所有调用方(高风险)
    2. non-stream 分支有 reasoning 捕获 + auto-continue,stream 分支缺失
    3. 强制统一可能引入新 latent bug
    4. V2-6(await)已修复最紧迫的 bug,统一是 nice-to-have

    决策: 补齐流式测试覆盖(上面 3 个测试),为未来统一铺路。
    """

    def test_stream_branch_has_test_coverage(self):
        """流式分支应有测试覆盖(为未来统一铺路)。"""
        src = open(
            repo_str("tests/unit/test_arch_deepening_candidates.py"),
            encoding="utf-8",
        ).read()
        assert "test_stream_branch_extracts_content_events" in src
        assert "test_stream_branch_done_event_fallback" in src
        assert "test_stream_branch_empty_when_no_content_no_done_reply" in src

