"""
ContextOrchestrator — 统一上下文构建模块

从 agent/context_orchestrator.py 提取，负责：
- 上下文系统初始化 (init_context_system)
- 上下文构建 (build_context) — Phase 2-5
- 系统提示构建 (build_system_prompt)
- 工具描述构建 (get_tools_description)
- 工具列表构建 (build_tools_for_llm)

设计原则：
- 深度模块：小接口，深实现
- 依赖注入：通过 agent_ref 访问 Agent 实例的属性
- 可独立测试：不依赖 Agent 类的完整初始化
"""

from neurova.core.logger import get_logger
from typing import Any, Dict, List, Optional
import datetime

from .builder import ContextBuilder
from .injector import UnifiedContextInjector
from .models import TokenBudget
from .orchestrator_tools import (
    ContextToolsMixin,
    _VECTOR_CACHES,
    _build_tools_for_llm,
    get_tool_call_format_hint,
    render_tools_description,
)
from .orchestrator_assembly import ContextAssemblyMixin
from .orchestrator_prompt import (
    ContextPromptMixin,
    SKILL_CATALOG_HEADER,
    SKILL_CATALOG_HINT,
)
from .orchestrator_reflection import (
    ContextReflectionMixin,
    dedupe_experience_sources,
    mark_injected_logs,
    select_reflection_logs,
)
from .orchestrator_runtime import ContextRuntimeMixin
from .orchestrator_budget import ContextBudgetMixin
from .orchestrator_fold import (
    ContextFoldMixin,
    FOLDED_REF_HASH_SAMPLES,
    _foldRecallWindowTurnsForShape,
)
from .orchestrator_window import ContextWindowMixin
from .recovery import assign_turn_ids
from neurova.core.data_root import dataPath

logger = get_logger(__name__)

class ContextOrchestrator(ContextToolsMixin, ContextBudgetMixin, ContextFoldMixin, ContextWindowMixin, ContextAssemblyMixin, ContextReflectionMixin, ContextPromptMixin, ContextRuntimeMixin):
    """统一上下文构建模块

    封装 Agent 的所有上下文构建相关操作，提供小接口、深实现。

    通过 agent_ref 访问 Agent 实例的：
    - config, memory_manager, storage
    - context_builder, llm_client
    - tool_router, _skill_registry
    - soul, personality
    - conversation_history
    - growth_log_manager, recall_engine
    """

    # 类级默认供 __new__ 直构路径读取；可变状态仍在 __init__ 中按实例创建。
    auto_compact_enabled: bool = True
    _WINDOW_CACHE_SLOTS: int = 8
    _last_folded_hashes: set = frozenset()
    _last_archived_window_hashes: set = frozenset()
    _turnReflectionCandidates: tuple = ()
    _reflectionMissStreak: Optional[dict] = None
    _turnAuthoredTexts: tuple = ()
    # 不设上限是显式契约；恢复上限时必须同批恢复截断计数与读数。
    _MAX_FOLD_GENERATIONS = None

    #: 最新一代的档号（1 = 最细分辨率档；旧摘要每被降一层 +1）。
    _FOLD_TOP_LEVEL = 1

    def __init__(
        self,
        agent_ref,
        use_pool: bool = True,
        auto_tag: bool = False,
        session_id: str = None,
    ):
        self._agent = agent_ref
        self.use_pool = use_pool
        self.auto_tag = auto_tag
        self._session_id = session_id
        self._last_view_hashes: set = set()

        self._window_summarizer = None
        # 摘要按真实会话身份分槽，避免不同会话共用折叠摘要。
        self._window_compaction_cache: dict = {}
        self._turn_collab: bool = False
        self._turn_room_id: str = ""
        self._DELTA_RESUMMARY_MSGS = 4
        self._fold_rollup_worker = None
        self._last_folded_hashes: set = set()
        self._turnReflectionCandidates: list = []
        self._reflectionMissStreak: dict = {}
        self._turnAuthoredTexts: list = []
        self._last_archived_window_hashes: set = set()

        import os as _os

        self.auto_compact_enabled = _os.environ.get("NEUROVA_AUTO_COMPACT", "1") != "0"
        self._window_hard_limit: Optional[int] = None

        self._poolCompressionRatio: Optional[float] = None
        self._poolEconomicsReadout: Dict[str, Any] = {}
        self._poolDiscardReadout: Dict[str, Any] = {}

        # 初始化 ContextPool（如果启用）
        if use_pool:
            from neurova.context_pool import ContextPool

            # 动态获取 Token 预算（带 provider 以便元数据精确命中当前服务商）
            model_name = getattr(agent_ref.config, "llm_model", "gpt-4")
            max_tokens = ContextPool.get_token_budget_for_model(model_name, provider_id=str(getattr(agent_ref.config, "llm_provider", "") or ""))

            self._context_health = self._emptyContextHealth()
            _ledger_db = self._buildLedgerDb(agent_ref)
            _summarizer = self._buildSummarizer(agent_ref)
            from neurova.context_pool import poolIdentityOf

            # 构造侧与查询侧同一次派生（此前 ctor 自己 getattr 一遍，恒兜成 default）
            _poolUser, _poolAgent, _poolSession = poolIdentityOf(agent_ref, session_id)

            self.context_pool = ContextPool(
                user_id=_poolUser,
                agent_id=_poolAgent,
                session_id=session_id,
                ledger_db=_ledger_db,
                summarizer=_summarizer,
                max_tokens=max_tokens,
                auto_tag=auto_tag,
                ttl_seconds=0,  # [无损归档] 池是永久归档，TTL 不门禁调取（永不丢失）
            )
            from neurova.context_pool_registry import get_registry

            get_registry().adopt(self.context_pool)
            logger.info(
                "ContextPool 初始化完成（无损归档模式），模型: %s，Token 预算: %s, session_id: %s",
                model_name, max_tokens, session_id,
            )
        else:
            self.context_pool = None


    @property
    def session_id(self) -> Optional[str]:
        """构造期会话初值，只读；本轮有效身份由 build_context 刷新。"""
        return self._session_id

    def _resolve_window_cache_key(self) -> str:
        """折叠摘要与工具裁剪共用的真实会话键；无身份轮落 direct 并计数告警。"""
        identity = self._resolveTurnSessionId()
        if identity:
            return identity
        self._noteIdentitylessTurn()
        # 折叠摘要槽与工具裁剪优先级共用本键；`__new__` 直构路径也必须可读。
        return "direct"


    # ---- 属性代理（方便内部访问） ----
    @property
    def config(self):
        return self._agent.config

    @property
    def memory_manager(self):
        return self._agent.memory_manager

    @property
    def context_builder(self):
        return self._agent.context_builder

    @property
    def tool_router(self):
        return self._agent.tool_router

    @property
    def skill_registry(self):
        # Bug C-6 修复：用 getattr 保护，避免未设置 _skill_registry 的 Agent 抛 AttributeError
        # 对比 line 99 growth_log_manager 已用 getattr，此处保持一致
        return getattr(self._agent, "_skill_registry", None)

    @property
    def soul(self):
        return self._agent.soul

    @property
    def personality(self):
        return self._agent.personality

    @property
    def conversation_history(self):
        return self._agent.conversation_history

    @property
    def growth_log_manager(self):
        return getattr(self._agent, "growth_log_manager", None)


    # microcompact 按工具结果载荷判定，不再与折叠保留条数共线。
    _TOOL_PAYLOAD_TRIGGER_TOKENS = 8000  # 绝对臂：载荷合计超过它即换指针
    _TOOL_PAYLOAD_TRIGGER_SHARE = 0.5  # 相对臂：载荷越过窗口实占的一半 = 工具输出撑满窗口
    _TOOL_PAYLOAD_WINDOW_SHARE = 0.1
    _TOOL_PAYLOAD_MIN_TOKENS = 2000  # 收益门槛：省下的还不抵指针开销时不动手
    _TOOL_RESULT_KEEP_SHARE = 0.5  # 保留窗：最新若干条累计载荷不超过载荷的一半
    _TOOL_RESULT_MIN_CHARS = 80  # 极短结果（状态码类）恒保留原文
    _TOOL_RESULT_SINGLE_CEILING = 20000


    # pool 预算先取视图安全份额，本层再取其中一份作为历史窗口。
    _WINDOW_SHARE_OF_POOL_BUDGET = 0.6
    _RECALL_FLOOR_SHARE = 0.05
    _RECALL_MIN_TOKENS = 1000
    _RECENT_CHANNEL_FLOOR = 0.75
    _RECENT_CHANNEL_BUDGET_SHARE = 0.3


    # A4（对照改进项）：按缓存画像自适应折叠目标（常量与判据单源在此）。
    _FOLD_TARGET_DEFAULT = 0.5     # 缓存生效/样本不足：浅折保前缀
    _FOLD_TARGET_NO_CACHE = 0.35   # 无有效前缀缓存：折得更深，视图直接进账单
    _CACHE_PROFILE_MIN_CALLS = 20  # 证据门槛：样本不足的模型不改折叠行为
    _CACHE_PROFILE_HIT_FLOOR = 0.05  # 命中低于此线 = 前缀缓存未生效


    def _build_current_time_section(self) -> str:
        """构建当前时间上下文段(供 build_system_prompt 调用)。

        格式:
            ## 当前时间
            当前日期:2026年6月28日 星期日
            时区:Asia/Shanghai (UTC+08:00)
            季节:秋;临近节日:国庆节(20天内)   ← 时间感知 hint，可缺省

        说明:
        - 日期用中文格式(YYYY年MM月DD日)+ 星期,便于 LLM 回答"今天星期几"。
        - [缓存稳定] 只保留日期精度,不再注入 时:分:秒——本段位于 system 固定
          前缀中,秒级时刻会使上下文前缀每秒变化,LLM prompt 缓存命中率归零。
          日期精度在一天之内保持前缀字节级稳定,且足以纠正训练截止日期误用。
        - 时区用 IANA 名称 + UTC 偏移,避免 LLM 误判时区。
        - 此段在 build_system_prompt 末尾,不影响既有 soul/personality/constitution 段。
        """
        now = datetime.datetime.now()
        today = now.date()
        weekdays_zh = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        weekday_zh = weekdays_zh[today.weekday()]

        # 获取本地时区(优先用 zoneinfo,回退到本地时间)
        try:
            from zoneinfo import ZoneInfo
            local_tz = ZoneInfo(self._get_local_timezone_name())
            tz_offset = local_tz.utcoffset(now)
            tz_name = str(local_tz)
        except Exception:
            # 回退:用系统本地时区偏移
            tz_offset = now.utcoffset() if now.utcoffset() else datetime.timedelta(0)
            tz_name = "Local"

        # 格式化 UTC 偏移为 +08:00 形式
        total_seconds = int(tz_offset.total_seconds())
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        tz_offset_str = f"{'+' if hours >= 0 else '-'}{abs(hours):02d}:{minutes:02d}"

        date_str = f"{today.year}年{today.month}月{today.day}日"

        # 时间感知 hint（季节/临近节日）：日级粒度，随日期字节稳定，可安全
        # 进入 system 固定前缀；经 envelope 单源取用，异常/为空不渲染该行。
        try:
            from neurova.context.envelope import build_system_time_hint

            time_hint = str(build_system_time_hint() or "")
        except Exception:  # noqa: BLE001 - hint 缺失不阻断时间段
            time_hint = ""
        hint_line = f"{time_hint}\n" if time_hint else ""

        return (
            f"\n\n## 当前时间\n"
            f"当前日期:{date_str} {weekday_zh}\n"
            f"时区:{tz_name} (UTC{tz_offset_str})\n"
            f"{hint_line}"
            f"提示:以上是系统注入的真实当前时间,请基于此时间回答用户的时间相关问题,"
            f"不要使用训练数据中的截止日期。"
        )


    async def get_tools_description(self) -> str:
        """获取工具描述文本，注入 system prompt。

        A1 单源化（工具面审计）：渲染消费 build_tools_for_llm 的同一份已筛选
        清单（生命周期过滤+可见性门控后的结果），条目数与 tools 参数严格一致。
        A4 预算：清单渲染走 render_tools_description（18000 字符预算降级）。

        注意：这里只列工具清单与使用策略，**不教任何调用语法**——
        原生 function calling 由 tools 参数承载；文本格式教学收敛在
        get_tool_call_format_hint()，仅供 provider 不支持原生 FC 的降级路径。
        （历史上无条件教 `[TOOL_CALL:]` 文本格式与原生 tools 双通道冲突，
        是弱模型不调用工具的首要根因）
        """
        try:
            tools = await self.build_tools_for_llm()
            if not tools:
                return ""
            description = render_tools_description(tools)
            browserSection = self._browserCapabilitySection(tools)
            return description + ("\n\n" + browserSection if browserSection else "")
        except Exception as e:
            logger.warning("构建工具描述失败: %s", e)
            return ""

    async def build_tools_for_llm(self) -> Optional[List[Dict]]:
        """聚合所有工具为 OpenAI function call schema（内置 + Skill + MCP + 插件）。

        实例方法：委托给底层 `_build_tools_for_llm` 实现，保持 `self` 注入，
        使 agent_core / chat_pipeline / context_facade 等调用方通过实例正常访问。
        管道顺序：聚合 → 生命周期 → 成员白名单（M11）→ 电脑模式门控（A2）→ 可见性门控 → Tool Search（A6）。
        """
        tools = self._apply_tool_lifecycle(await _build_tools_for_llm(self))
        tools = self._apply_member_allowlist(tools)
        tools = self._apply_computer_mode_gate(tools)
        tools = await self._apply_visibility_gate(tools)
        return self._apply_tool_search_compaction(tools)
