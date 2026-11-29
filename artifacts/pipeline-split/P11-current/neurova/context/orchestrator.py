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

#: 技能目录段的标题与提示语——同一函数的两条注册表分支共用一份，防两处措辞漂移。

#: SC-5：manual_compact 回执透传的被折 hash 样本上限（长度纪律：有界透传，
#: 不随折叠规模膨胀——全量 hash 在池索引里，可经 recall_context_span 下钻取回）。



# 反思注入/渲染单源在 models（信封渲染层使用）。P3（2026-09-15）后反思不再
# 截断直注 system 行——池/候选池均存全文，封顶只发生在信封块（injector）。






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

    # P0-2：自动压缩默认开启（类级默认兜底 __new__ 直构路径；__init__ 按 env 覆盖）
    auto_compact_enabled: bool = True

    # D2：折叠摘要缓存槽上限。声明为类级常量——`__new__` 直构路径（测试/工具）
    # 不跑 __init__ 也要能取到，否则一次实例化方式差异就让缓存失去上限。
    _WINDOW_CACHE_SLOTS: int = 8

    # B6-10 批次 B：折叠/归档指纹集的类级空默认。判据消费面
    # （`context/fold_integrity.py`）直接读这两个属性——`__new__` 直构路径不跑
    # `__init__`，没有默认值会让「折叠零丢失」判据在测试/工具路径上抛
    # AttributeError（那是判据被绕过，不是判据成立）。两者只被整体赋值、
    # 从不就地增删元素，故类级 set 共享没有串改风险。
    _last_folded_hashes: set = frozenset()
    _last_archived_window_hashes: set = frozenset()

    #: B6-11（决策 D5）：记账在装配出口进行，故这两个容器在 `__new__` 直构路径
    #: （测试/工具）也要能读 —— 缺默认值会让"进视图才记账"在那些路径上抛
    #: AttributeError，等于判定被绕过。候选表只整体重绑（取类级空元组即可）；
    #: 连击表要按 id 就地读写，故类级默认取 `None`（可变默认值会被直构路径
    #: 共享并串改），由 `_reflectionMissStreaks()` 惰性补一份实例级 dict。
    _turnReflectionCandidates: tuple = ()
    _reflectionMissStreak: Optional[dict] = None
    #: 同上：本轮"对话原文"（当轮输入 + 会话历史），进视图判定刨除用；只整体重绑。
    _turnAuthoredTexts: tuple = ()

    #: 折叠分代的层数上限。**不设上限**（`None`），由负责人 2026-09-25 裁定删掉
    #: 原值 5（工单 §12.1：档数不设上限，轨迹越长档数自然增长）。
    #:
    #: 上限真实代价是把当时最深的一档**丢弃**，而"轨迹越长档数自然增长"正是分辨率
    #: 梯度成立的前提。原有限制理由（台账 §23.1："进程内易失态不可只增"）不成立：
    #: 代际栈不是只增容器 —— 每轮折叠是"+1 新代 / 既有代各降一层"的**等量代换**，
    #: 深度恒等于活代数，本身有界；真正随会话时长累加的只有 `fold_layers` 里的
    #: 计数（`demoted`），而计数不占内存、正是读数的意义。
    #:
    #: 声明为类级常量且取 `None`（而非直接删掉）：无上限是**显式契约**，要有可断言
    #: 的落点（`tests/unit/context/test_fold_generation_t11a.py` 的
    #: `test_no_truncation_readout_when_uncapped` 断言它为 `None`）；直接删掉该属性
    #: 只会让"上限没了"退化成注释里的一句话。截断读数字段一并**退役**（单源口径）：
    #: 无上限即永不可能截断，留着一个恒 0 的字段就是谎报面（协作红线：不留断点）。
    #: 若日后要重新加上限，须同批恢复截断计数与读数，不得静默丢层。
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
        # 根因 C 修复: 持有 session_id 标识, 让 session 隔离在 pool/chunk 级别都生效
        self._session_id = session_id
        # P1-1④ ack 集：最近一次 build_context 视图内的池 chunk hash
        self._last_view_hashes: set = set()

        # 修2（2026-09-09）：对话窗口 token 预算压缩
        # _window_summarizer: async (dropped_msgs, previous_summary) -> Optional[str]
        # _window_compaction_cache: session_id -> {"summary", "covered_hashes"}
        # （已摘要覆盖的消息 hash，跨轮增量摘要不重复调 LLM）
        self._window_summarizer = None
        # 折叠摘要缓存：按**轮次作用域**分槽（`chat_room_id or session_id`），
        # 每槽 {"summary", "covered", "last_count"}。
        # P1-1：旧实现按 `self.session_id or "_"` 记账，而 session_id 恒 None
        # → 整个 Agent 生命周期内所有会话共用一条摘要（B 会话视图注入 A 会话摘要）。
        self._window_compaction_cache: dict = {}
        # 本轮协作语境（_resolve_turn_scope 的输入；build_context 每轮刷新）
        self._turn_collab: bool = False
        self._turn_room_id: str = ""
        # 增量防抖阈值（类级常量语义）：距上次摘要新追加消息数 ≤ 此值时复用缓存摘要
        self._DELTA_RESUMMARY_MSGS = 4
        # T-11e：折叠 rollup 后台 worker（懒建；`NEUROVA_CONTEXT_ROLLUP=0` 时不建）。
        # 关键路径只付 1 次摘要调用，失败批次的补做在它那里，见 `foldRollupWorker`。
        self._fold_rollup_worker = None
        # 本轮刚折叠消息的 hash 集（当轮 draw 防召回；下轮起正常参与语义召回）
        self._last_folded_hashes: set = set()
        # B6-11（决策 D5）：本轮选中的反思条目（记账在装配出口按**真视图**判定）+
        # 逐条目的「连续未进视图」计数（进视图即清零，达阈值走既有降档）。
        self._turnReflectionCandidates: list = []
        self._reflectionMissStreak: dict = {}
        self._turnAuthoredTexts: list = []
        # 归档侧指纹集（B6-10 批次 B：折叠零丢失判据的**唯一**物证）。
        # 它在 _archive_conversation_to_pool 写入、在 context/fold_integrity.py
        # 读取（判据的唯一消费面），读数并进 get_context_health()["fold_integrity"]
        # ——留下即被校验，不留空账。类级默认见下方声明（`__new__` 直构路径也要能读）。
        self._last_archived_window_hashes: set = set()

        # P0-2：自动压缩开关 + 上下文窗口硬顶
        # - auto_compact_enabled：默认 True（存量折叠行为不回退）；env 关闭
        # - _window_hard_limit：min(窗口预算, 模型上下文×90%) 的硬顶；
        # None=按 llm_router 元数据动态解析，测试/运维可直接赋值覆盖
        import os as _os

        self.auto_compact_enabled = _os.environ.get("NEUROVA_AUTO_COMPACT", "1") != "0"
        self._window_hard_limit: Optional[int] = None

        # 压缩经济性判据（Issue #289 · 002）：池分支的读数位。
        # 跨趟反馈与丢弃归因都落这里，池与非池共用同一份判据（不新造第二体系）。
        self._poolCompressionRatio: Optional[float] = None
        self._poolEconomicsReadout: Dict[str, Any] = {}
        self._poolDiscardReadout: Dict[str, Any] = {}

        # 初始化 ContextPool（如果启用）
        if use_pool:
            from neurova.context_pool import ContextPool

            # 动态获取 Token 预算
            model_name = getattr(agent_ref.config, "llm_model", "gpt-4")
            max_tokens = ContextPool.get_token_budget_for_model(model_name)

            # P1-1③ 接线：驱逐台账持久层（WAL+FTS5，按 agent 分库）+
            # 摘要压缩器（经 agent.llm_client.chat 桥接真 LLM）。
            # P2-5/D5：两处装配都记进 `_context_health` 并**允许下一轮重试**——
            # 改前失败只留一行 warning、能力永久关闭，读数面上看不见。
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
            # B6-3/B6-4：按身份登记**这个**池，让读侧（端点 /context/build、
            # 工作流上下文节点、按身份取池的消费方）取到同一实例。不登记的话
            # 读侧取不到就只能各自新建——那正是 P2-3"写入即丢"的根因。
            from neurova.context_pool import poolIdentityOf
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
        """实例的**初值**会话身份（构造期入参），只读。

        B6-10 批次 D：会话身份此前有**两个写入方** —— 构造期入参，以及
        `set_session_id`（零生产调用点的第二份事实源）。两者并存时"实例身份"
        与"本轮有效会话"谁为准没有单一答案，故第二写入方已删净（审计 D2 的裁决
        是退役它的裁剪职责，裁剪现由 `_window_cache_slot()` 的槽位上限承担；
        剩下的赋值语义与 `build_context` 的每轮刷新重复，故一并收口）。

        现约定：本属性是**不可变的初值**；"本轮有效会话"由 `build_context` 每轮
        以 `chat_room_id or self.session_id` 写入 `context_pool.session_id` 与
        `_turn_room_id`，那是唯一的可变写入点。要换会话就用 `chat_room_id` /
        `ctx.session_id` 走每轮刷新，不要在实例上改初值。
        """
        return self._session_id


    def _resolve_window_cache_key(self) -> str:
        """折叠摘要缓存的键：**真实会话身份**（见 `_resolveTurnSessionId` 的回落链）。

        注意与"记忆作用域"的分工：作用域是**隔离策略**（单聊恒 `direct`，
        用于判定"能不能看见"），而缓存键是**身份**——两个不同的单聊会话
        作用域都是 `direct`，但摘要绝不能互相串。旧实现用 `self.session_id or "_"`
        记账，session_id 恒 None → 所有会话共用一条（P1-1 跨会话串台）。

        身份取不到时落 `direct`，但**必须可见**：计数 + 首次 warning
        （`get_context_health()["turn_identity"]`）——静默共用槽正是
        T-03b 缺陷的形态，不能换个位置再犯一次。
        """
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

    # ══════════════════════════════════════════════════════════════
    # 初始化
    # ══════════════════════════════════════════════════════════════







    # ══════════════════════════════════════════════════════════════
    # 上下文构建
    # ══════════════════════════════════════════════════════════════









    # ── microcompact（工具结果占位清除）的两根轴（Issue #90 · T-10c 前置裁定）──
    #
    # 裁定口径（2026-09-25 负责人）：**裁掉共线**，同时**整合**「未触发折叠但工具
    # 输出已撑满窗口」那一段的价值。改前的两根轴都取错了对象，且两处"最近 3 条"
    # 是**同一个数**，稳态上互相抵消（台账 §21.1 的共线）：
    #
    # - **触发**看**整窗** token（>8000），而真序列是**先折叠再 microcompact**：
    #   折叠一旦发生就把窗口压到预算一半以下（8k 档实测 4579 < 8000），触发判据
    #   在它唯一该起作用的那些轮次上恒假；
    # - **保留**看条数（最近 3 条），而 3 恰是折叠保留窗（`keep_min_messages=6`
    #   条消息 = 3 组工具轮）留下的行数 → `len(tool_positions) <= 3` 直接返回。
    #
    # 现两根轴都按**它真正管辖的量**——工具结果载荷 token——声明，与折叠的
    # "保留几条消息"不再共用一个数，折叠发生后仍然动手：
    _TOOL_PAYLOAD_TRIGGER_TOKENS = 8000  # 绝对臂：载荷合计超过它即换指针
    _TOOL_PAYLOAD_TRIGGER_SHARE = 0.5  # 相对臂：载荷越过窗口实占的一半 = 工具输出撑满窗口
    # 窗口自适应（对照改进追问批）：绝对臂随模型窗口放大（×10%）——大窗口
    # 模型容忍更大的工具结果原文驻留，小窗口模型维持原线。
    _TOOL_PAYLOAD_WINDOW_SHARE = 0.1
    _TOOL_PAYLOAD_MIN_TOKENS = 2000  # 收益门槛：省下的还不抵指针开销时不动手
    _TOOL_RESULT_KEEP_SHARE = 0.5  # 保留窗：最新若干条累计载荷不超过载荷的一半
    _TOOL_RESULT_MIN_CHARS = 80  # 极短结果（状态码类）恒保留原文
    # B7（对照改进项）：单条巨结果封顶线——即便它是最新一条也换占位指针
    # （CCR 同语义：巨结果当轮把窗口顶高、逼出不必要的整窗折叠；原文在池，
    # 模型凭 call=<id> 直取）。取 20000：常规大结果（数 K token）仍原文驻留
    # （T-10c 裁定的"最新结果模型立即可用"不受影响），只封病理级巨结果。
    _TOOL_RESULT_SINGLE_CEILING = 20000







    # ══════════════════════════════════════════════════════════════
    # 修2（2026-09-09）：对话窗口 token 预算 + 自动压缩
    # ══════════════════════════════════════════════════════════════

    # 窗口份额（口径审计 2026-09-14，显式化）：get_token_budget_for_model
    # 返回值 = 模型窗口 ×0.6 视图安全系数（pool 侧钉死契约，3 个消费方依赖，
    # 不可动）；本层再取其 60% 作为对话历史窗口份额。两层组合 = 模型窗口的
    # **约 36%**——这是 kai 3.5 万 token 事故修复（4d1383a7）既定的成本控制
    # 口径，不是双重折减 bug：pool 系数管"视图 vs 窗口"，本层系数管"历史
    # 在 prompt 里的份额"，语义不同层。改动任何一层前先看本注释。
    _WINDOW_SHARE_OF_POOL_BUDGET = 0.6

    # 召回额度地板（D3 裁决：地板按模型上下文自适应，取向以提升前缀缓存命中率
    # 优先——倾向跨轮**小而稳定**的召回集合，而不是"多召回更懂你"）。
    #
    # 为什么是份额而不是常数：固定 1000 在 8k 模型上相对过宽（挤掉窗口份额），
    # 在 128k 模型上又过窄（召回被压到几乎不可用）。改为窗口预算的既定份额，
    # 并保留绝对下限——窗口预算极小时额度不得退化为 0（那等于取消召回）。
    _RECALL_FLOOR_SHARE = 0.05
    _RECALL_MIN_TOKENS = 1000

    # B10 解法·双通道之近轮通道（常量单源）：门槛比输入通道更严（间接锚），
    # 预算封顶为召回额度的份额——泄漏从缺陷变成受控、带标注的近轮上下文。
    _RECENT_CHANNEL_FLOOR = 0.75
    _RECENT_CHANNEL_BUDGET_SHARE = 0.3






    # A4（对照改进项）：按缓存画像自适应折叠目标（常量与判据单源在此）。
    _FOLD_TARGET_DEFAULT = 0.5     # 缓存生效/样本不足：浅折保前缀
    _FOLD_TARGET_NO_CACHE = 0.35   # 无有效前缀缓存：折得更深，视图直接进账单
    _CACHE_PROFILE_MIN_CALLS = 20  # 证据门槛：样本不足的模型不改折叠行为
    _CACHE_PROFILE_HIT_FLOOR = 0.05  # 命中低于此线 = 前缀缓存未生效










    # ── SC-1/SC-2/SC-8：软抑制与保护（信号源 run 台账 / MetaLedger，**只读**） ──








    # ── S6'：折叠基线跨重启持久化（时间线是事实源，复用冷却事件落盘面） ──




    # ── SC-7：反思节律对齐折叠（信号源 MetaLedger，**只读**） ──













    # ══════════════════════════════════════════════════════════════
    # 系统提示构建
    # ══════════════════════════════════════════════════════════════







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


    # ══════════════════════════════════════════════════════════════
    # 工具构建
    # ══════════════════════════════════════════════════════════════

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
        管道顺序：聚合 → 生命周期过滤/排序 → 成员白名单收窄（M11）→ 可见性门控
        （A2）→ Tool Search 压缩（A6）。
        """
        tools = self._apply_tool_lifecycle(await _build_tools_for_llm(self))
        tools = self._apply_member_allowlist(tools)
        tools = await self._apply_visibility_gate(tools)
        return self._apply_tool_search_compaction(tools)
