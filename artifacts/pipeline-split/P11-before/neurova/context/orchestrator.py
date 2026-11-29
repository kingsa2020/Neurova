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
SKILL_CATALOG_HEADER = "## 可用技能目录"
SKILL_CATALOG_HINT = "可用 $技能名 显式调用完整内容。"

#: SC-5：manual_compact 回执透传的被折 hash 样本上限（长度纪律：有界透传，
#: 不随折叠规模膨胀——全量 hash 在池索引里，可经 recall_context_span 下钻取回）。



# 反思注入/渲染单源在 models（信封渲染层使用）。P3（2026-09-15）后反思不再
# 截断直注 system 行——池/候选池均存全文，封顶只发生在信封块（injector）。


def select_reflection_logs(growth_log_manager, total_limit: int = 3, validated_limit: int = 2) -> list:
    """P3 注入分层（效力闭环 2026-09-15）：

    - 资格：VALIDATED / APPLIED / PENDING（rejected/archived 排除——负反馈
      与过期治理在此收口，脱离恒定注入但仍可被池语义召回）；
    - 排序：已验证按置信 top2 优先；不足名额用待应用/待验证（最新优先）补足；
    - 总量 ≤3 条，取代旧 validated(3)+pending(2) 的 5 条恒定噪声。
    """
    if not growth_log_manager:
        return []
    from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionLogStatus

    entries = growth_log_manager.read_logs(limit=50)
    validated = sorted(
        [e for e in entries if e.status == ReflectionLogStatus.VALIDATED],
        key=lambda e: e.confidence,
        reverse=True,
    )[:validated_limit]
    others = [
        e for e in entries if e.status in (ReflectionLogStatus.PENDING, ReflectionLogStatus.APPLIED)
    ]  # read_logs 已按时间倒序
    selected = list(validated)
    selected.extend(others[: max(0, total_limit - len(selected))])
    return selected


async def mark_injected_logs(growth_log_manager, logs: list) -> None:
    """P0a 注入即生效：pending→applied（幂等，已 applied 不重写），
    本轮注入 id 痕迹挂 turn ContextVar 供落盘/效力裁决。"""
    from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionLogStatus
    from neurova.core.turn_context import set_turn_injected_reflections

    for entry in logs:
        if entry.status == ReflectionLogStatus.PENDING:
            await growth_log_manager.mark_as_applied(entry.id)
    set_turn_injected_reflections([e.id for e in logs])


class ContextOrchestrator(ContextToolsMixin, ContextBudgetMixin, ContextFoldMixin, ContextWindowMixin):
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

    def _emptyContextHealth(self) -> Dict[str, Dict]:
        """降级/身份读数各字段的空形状（**单源**：`__init__`、直构路径与
        `get_context_health` 都取它，不在三处各写一份字段表）。

        字段语义：
        - `ledger` / `summarizer`：装配降级（P2-5），`enabled=False` 时
          `last_error` 必非空（点名原因）；
        - `fold_integrity`：折叠零丢失对账（B6-10 批次 B），形状来自校验模块；
        - `turn_identity`：每轮会话身份的解析结果（T-03b）。落到 `direct`
          意味着本轮所有单聊共用同一个折叠摘要槽——静默共用正是本缺陷的形态，
          所以计数与 `last_key` 必须可读。
        - `tool_turns`：每轮视图内的工具轮计数（T-10d，工单 §11.5）——`assistant.tool_calls`
          行数 / `tool` 行数 / 旧数据降级次数，以及 `declared_ids` 与实际
          `tool_call_id` 不匹配的告警。**降级次数取自 `SessionManager` 的计数器本体**
          （单一事实源），不在编排器另记一份。
        - `fold_layers`：折叠分代的代际栈读数（T-11a，工单 §12.4）。`levels` 是
          代际栈深度（含最新一代；**尚无折叠时为 0**，不虚报已有梯度），`demoted`
          是累计被降层的旧摘要数。**无截断字段**：代际栈不设上限（工单 §12.1，
          负责人 2026-09-25 裁定删掉原上限 5），无上限即永不可能截断 —— 留一个
          恒 0 的字段就是谎报面。若日后恢复上限，须同批恢复截断计数与读数。
          读数是**最近一次折叠所在会话槽**的形态（折叠缓存按会话分槽），
          `demoted` 为累计量；这与同面 `turn_identity` / `microcompact`
          的"最近一次"口径一致，故不另造第二份逐会话读数。
        - `fold_index`：折叠层索引读数（T-11b，工单 §12.4）。`nodes` 是池内
          **带 covers 的层节点数**，`levels` 是档数，`unparsable` 是解析不出
          covers/层序的 SUMMARY 节点数（解析失败率必须为 0），`uncovered` 是
          「覆盖闭合」的反例数（已折叠原文的 hash 不在任何档 covers 内）。
          读数取自池的**唯一读面** `summaryLayers()`（含持久读回），编排器不
          在这里另算一份索引——两份索引必然漂移。
        - `fold_rollup`：折叠 rollup 后台补做的读数（T-11e，工单 §12.6/§12.7 判据 6）。
          关键路径每轮至多一次摘要 LLM 调用（`summary_call_budget=1`）；失败批次交
          `ContextRollupWorker` 后台补做，`succeeded` 才推进覆盖账。
          `dispatched` / `succeeded` / `failed` / `dropped`（队列有界，超出即丢并计数）
          / `in_flight`；失败必须点名 `last_error`（后台不是"发后不管"，异常在此可见）。
        - `fold_resolution`：分辨率装配读数（T-11c，工单 §12.6/§12.7 判据 1、2）。
          `levels` 是**视图本轮实际装配的档数**，`level_budgets` 是各档授予的
          token 预算（阶梯单源 `context/fold_resolution.py`），相邻预算比恒为
          `budget_ratio`（= 4，即 1:4:16 的相邻比）。索引里存在但未被装配的深档
          计入 `dropped_levels`（不静默丢层：它们仍可由 covers_ref 确定性下钻）；
          被预算裁掉的字符数计入 `truncated_chars`（截断必须可见）。
          开关 `NEUROVA_CONTEXT_FOLD_RESOLUTION=0` 时 `enabled=False` 且只装栈顶一档。
        - `microcompact`：工具结果占位清除的触发回执（T-10c 前置裁定后的可观测面）。
          `calls` 与 `triggered_calls` 分开记，"没触发"与"没跑"因此可分；
          `last_*` 是最近一次的强度（载荷 / 触发线 / 替换与保留条数）。
        - `reflection_injection`：反思「进视图才记账」的读数（B6-11 / 决策 D5）。
          `selected` 是本轮选中的条数，`entered_view` 是真进了视图注入面的条数，
          `missed` = 两者之差（"选中了但没到模型面前"必须可见，否则幻影注入
          只是从 `applied` 挪到了看不见的地方）；`demoted` 是被降档兜底处置的
          条数（连续 `VIEW_MISS_LIMIT` 轮未进视图，走既有 `register_negative_feedback`）。
        """
        return {
            "ledger": {"enabled": False, "attempts": 0, "last_error": None},
            "summarizer": {"enabled": False, "attempts": 0, "last_error": None},
            "fold_integrity": self._foldIntegrityEmptyReport(),
            "turn_identity": {"identityless": 0, "resolved": 0, "last_key": None, "last_error": None},
            "fold_layers": {
                "levels": 0,
                "demoted": 0,
                "last_summary_chars": 0,
            },
            "fold_index": {
                "nodes": 0,
                "levels": 0,
                "unparsable": 0,
                "uncovered": 0,
                "last_error": None,
            },
            "fold_rollup": {
                "dispatched": 0,
                "succeeded": 0,
                "failed": 0,
                "in_flight": 0,
                "dropped": 0,
                "last_error": None,
            },
            "fold_resolution": {
                "enabled": True,
                "levels": 1,
                "dropped_levels": 0,
                "budget_ratio": 4,
                "level_budgets": (),
                "truncated_chars": 0,
                "last_error": None,
            },
            # B5（对照改进项）：折叠触发判据读数。`last_reason` 取封闭原因集
            # （fold_trigger 模块），增长门主动折叠计入 `proactive_folds`。
            "fold_trigger": {
                "last_reason": None,
                "should_fold": False,
                "last_occupancy": 0.0,
                "last_growth_tokens": 0,
                "last_growth_msgs": 0,
                "proactive_folds": 0,
            },
            # SC-1/SC-2/SC-8（对照改进项）：软抑制与保护读数。相位/卡住命中
            # 各自计数（抑制必须可见，不留静默）；`lesson_protected_last` 是
            # 最近一次折叠因活跃教训豁免的消息条数；`last_stuck_reason` 取
            # avoid_tool / tool_failure（封闭词表），无命中为 None。
            "fold_suppression": {
                "phase_hits": 0,
                "stuck_hits": 0,
                "cache_hits": 0,
                "protected_all_hits": 0,
                "lesson_protected_last": 0,
                "last_stuck_reason": None,
            },
            # P0-1（上下文工程十轴 · 轴8）：缓存盈亏平衡闸读数。`reason` 取
            # 判据封闭集合（compression_economics.CACHE_BREAK_EVEN_REASONS）；
            # `savings`/`rewrite_cost` 是判据的两个数值（同源，不另算一份）。
            "cache_break_even": {
                "model": None,
                "provider": None,
                "remaining_steps": 0,
                "tokens_saved_per_call": 0,
                "invalidation_tokens": 0,
                "savings": 0.0,
                "rewrite_cost": 0.0,
                "defer": False,
                "reason": None,
                "last_error": None,
            },
            # SC-6（对照改进项）：折叠后 N 轮召回率读数（折叠时机质量的量化
            # 指标，池形态独有）。分母 = 被折叠区间 hash 数（去重），分子 =
            # 折叠后 N 轮内被召回的区间数；`recall_rate` = 分子/分母（分母 0
            # → 0.0）。账本单源在 budget_report（折叠事件 × 抽屉命中），
            # 这里是只读聚合面；N 取具名常量（env 可覆盖）。
            "fold_recall": {
                "window_turns": _foldRecallWindowTurnsForShape(),
                "fold_events": 0,
                "denominator": 0,
                "numerator": 0,
                "unrecalled": 0,
                "recall_rate": 0.0,
                "last_error": None,
            },
            # A1（对照改进项）：尺子校准读数——当前模型实测偏差因子与校准后
            # 预算（因子中性 1.0 = 未应用）。
            "token_calibration": {
                "model": None,
                "factor": 1.0,
                "last_budget_tokens": None,
            },
            # A4（对照改进项）：缓存画像与自适应折叠目标读数。
            "cache_adaptive": {
                "model": None,
                "calls": 0,
                "hit_rate": 0.0,
                "sufficient": False,
                "fold_target_ratio": 0.5,
            },
            "microcompact": {
                "calls": 0,
                "triggered_calls": 0,
                "last_replaced": 0,
                "last_kept": 0,
                "last_payload_tokens": 0,
                "last_trigger_tokens": 0,
            },
            "reflection_injection": {
                "selected": 0,
                "entered_view": 0,
                "missed": 0,
                "demoted": 0,
                "last_error": None,
            },
            # P1-6：注入 write-ahead 账本完整性读数（恢复/审计侧核验）。
            # rows/ok/broken/last_seq 来自 injection_ledger.verifyInjections；
            # restore_* 来自恢复链路的核验（noteRestoreVerification 写入本槽）。
            "injection_ledger": {
                "rows": 0,
                "ok": 0,
                "broken": 0,
                "last_seq": None,
                "restore_match": None,
                "restore_seq": None,
                "restore_rows": 0,
                "last_error": None,
            },
            # Issue #289 002：池分支压缩经济性判据读数。字段与注入器侧
            # `_lastEconomicsReadout` **同名同义**（同一份判据的两个接入点，
            # 不另立第二套口径）；`discarded`/`reason` 只在真的弃封时出现，
            # 故这里是形状而非恒定值 —— 「没弃封」与「没跑过」因此可分。
            "compression_economics": {
                "enabled": False,
                "action": None,
                "profit": 0,
                "cost": 0,
                "prior_ratio": None,
                "deferred_reason": None,
                "discarded": False,
                "reason": None,
                "last_error": None,
            },
            "tool_turns": {
                "turns": 0,
                "tool_call_rows": 0,
                "tool_rows": 0,
                "degraded_turns": 0,
                "rebuilt_pairs": 0,
                "rebuilt_tool_rows": 0,
                "killswitch_off": 0,
                "declared_mismatch": 0,
                "last_error": None,
            },
        }

    def _contextHealthSlot(self, key: str) -> Dict[str, Any]:
        """取（或建）读数槽：直构路径没跑 `__init__` 时按需补一份空形状。"""
        health = getattr(self, "_context_health", None)
        if health is None:
            health = self._context_health = self._emptyContextHealth()
        return health.setdefault(key, dict(self._emptyContextHealth()[key]))

    def _recordTurnIdentity(self, resolved: Optional[str]) -> None:
        """记账本轮会话身份的解析结果（唯一写入方=每轮构建路径）。

        入参是**回落链的原始结果**（可能为 None），不是回落后的键 —— 否则一个
        真叫 `direct` 的会话会被误判成"无身份轮"。

        无身份轮（`resolved is None`）**必须可见**：计数 + 首次 warning。
        这类轮次共用同一个折叠摘要槽，正是本次缺陷的形态，靠日志猜不是可观测面。
        """
        record = self._contextHealthSlot("turn_identity")
        record["last_key"] = resolved or "direct"
        if resolved is None:
            record["identityless"] += 1
            if record["identityless"] == 1:
                logger.warning(
                    "本轮无会话身份，折叠摘要与其他无身份轮共用 direct 槽"
                    "（每轮身份单源 `agent.current_session_id` 为空）"
                )
        else:
            record["resolved"] += 1

    def _foldIntegrityEmptyReport(self) -> Dict[str, Any]:
        """折叠零丢失读数的空形状（与校验模块同源，不复制字段表）。"""
        from neurova.context.fold_integrity import EMPTY_REPORT

        return dict(EMPTY_REPORT)

    def _buildLedgerDb(self, agent_ref):
        """装配驱逐台账持久层（失败如实登记，不静默、不粘死）。"""
        record = self._context_health["ledger"]
        record["attempts"] += 1
        try:
            from neurova.context.eviction_ledger_db import EvictionLedgerDB
            from neurova.core.agent_workspaces import get_agent_context_ledger_path

            # 身份只取**真串**：此前是 `getattr(agent_ref, "agent_id", "default")`，
            # 那个默认值兜不住替身——桩件上 `agent_id` 是一个自动生成的 MagicMock，
            # 取到的不是标量却被当身份直接拼成目录路径（`str()` 一包连类型都没得判），
            # 于是整座台账装配失败、池子照建而 `_ledger_db` 恒 None。
            # 不是"替身不合法"，是这里没做身份归一：与 `_build_metacog_lessons` 同一口径
            # （取不到真串就不建那条连接）。id 的合法形态仍归 `agent_workspaces` 单源。
            from neurova.context_pool import identityStrings

            agentId, userId = identityStrings(agent_ref)
            if not agentId:
                raise ValueError("agent 身份不可用（未取到真实 agent_id），本轮不建驱逐台账")
            db = EvictionLedgerDB(
                db_path=str(get_agent_context_ledger_path(agentId)),
                user_id=userId or "default",
                agent_id=agentId,
            )
        except Exception as e:  # noqa: BLE001 - 装配失败不阻断池构造，但必须可见
            record["enabled"] = False
            record["last_error"] = f"{type(e).__name__}: {e}"
            logger.warning("驱逐台账初始化失败（回退内存台账，后续轮次将重试）: %s", e)
            return None
        record["enabled"] = True
        record["last_error"] = None
        return db

    def _buildSummarizer(self, agent_ref):
        """装配摘要压缩器（失败如实登记；成功一次即不再重建）。"""
        record = self._context_health["summarizer"]
        if record["enabled"]:
            pool = getattr(self, "context_pool", None)
            return getattr(pool, "_summarizer", None)
        record["attempts"] += 1
        try:
            from neurova.context.summarizing_compressor import SummarizingCompressor

            async def _llm_digest_call(prompt: str) -> str:
                """摘要 LLM 桥：MultiModelLLMClient.chat 的 dict 契约提取 content"""
                response = await agent_ref.llm_client.chat(
                    [{"role": "user", "content": prompt}],
                    model=getattr(agent_ref.config, "llm_model", None),
                )
                if isinstance(response, dict):
                    return str(response.get("content") or "")
                return str(getattr(response, "content", "") or "")

            summarizer = SummarizingCompressor(llm_call=_llm_digest_call, timeout_s=60)
        except Exception as e:  # noqa: BLE001 - 装配失败不阻断池构造，但必须可见
            record["enabled"] = False
            record["last_error"] = f"{type(e).__name__}: {e}"
            logger.warning("摘要压缩器初始化失败（摘要回写停用，后续轮次将重试）: %s", e)
            return None
        record["enabled"] = True
        record["last_error"] = None
        return summarizer

    def _retryContextAssemblies(self) -> None:
        """重试此前装配失败的上下文部件（幂等：已启用的部件不会重建）。"""
        health = getattr(self, "_context_health", None) or {}
        pool = getattr(self, "context_pool", None)
        if pool is None:
            return
        if not (health.get("ledger") or {}).get("enabled"):
            ledger = self._buildLedgerDb(self._agent)
            if ledger is not None:
                pool._ledger_db = ledger
                pool._registerLedgerRows()
        if not (health.get("summarizer") or {}).get("enabled"):
            summarizer = self._buildSummarizer(self._agent)
            if summarizer is not None:
                pool._summarizer = summarizer

    def get_context_health(self) -> Dict[str, Dict]:
        """上下文域降级读数（**单源**：编排器持有，池侧读同一份）。

        P2-5：审计要求"降级有可观测读数与重试/恢复路径，不以 warning 代替"。
        回 `attempts` / `enabled` / `last_error` 三元组：`enabled=False` 时
        `last_error` 必非空（点名声明的失败原因），消费方无需解析日志。
        """
        health = getattr(self, "_context_health", None) or {}
        empty = self._emptyContextHealth()
        snapshot = {key: dict(health.get(key) or value) for key, value in empty.items()}
        # T-11b：层索引读数取自池的**唯一读面**（含持久回读），不在这里另算一份。
        # 池缺席/读面失败时保留空形状（读数不为幻觉），失败原因由池侧点名。
        pool = getattr(self, "context_pool", None)
        reader = getattr(pool, "foldIndexHealth", None)
        if callable(reader):
            try:
                snapshot["fold_index"] = {**empty["fold_index"], **reader(self._foldedHashes())}
            except Exception as exc:  # noqa: BLE001 - 读数失败不影响其余读数
                snapshot["fold_index"]["last_error"] = f"{type(exc).__name__}: {exc}"
        # T-11e：rollup 后台补做的读数取自 worker 本体（它才是派发/成败的记账处），
        # 编排器不另记一份——两份账必然漂移（教义第 6 条）。开关关闭/尚未懒建时
        # 保留空形状（读数不为幻觉）。
        worker = getattr(self, "_fold_rollup_worker", None)
        reader = getattr(worker, "stats", None)
        if callable(reader):
            try:
                snapshot["fold_rollup"] = {**empty["fold_rollup"], **reader()}
            except Exception as exc:  # noqa: BLE001 - 读数失败不影响其余读数
                snapshot["fold_rollup"]["last_error"] = f"{type(exc).__name__}: {exc}"
        # SC-6：折叠后 N 轮召回率读数（budget_report 单源账本聚合，进程级口径；
        # /metrics 的 observe_context_health 逐字段搬数值，无需另造端点）。
        try:
            from neurova.context.budget_report import foldRecallReadout

            snapshot["fold_recall"] = {**empty["fold_recall"], **foldRecallReadout()}
        except Exception as exc:  # noqa: BLE001 - 读数失败不影响其余读数
            snapshot["fold_recall"] = {
                **empty["fold_recall"],
                "last_error": f"{type(exc).__name__}: {exc}",
            }
        # Issue #289 002：池分支压缩经济性读数并进**既有**观测面。写进私有字段
        # 等于写进日志 —— 事后既查不到"这轮该不该压"，也查不到"整封是不是被丢了"，
        # 与"净损失路径不可归因"是同一形态换个位置（本仓对只写不读的处置一贯如此：
        # 接上既有读面，不新开第二套读数体系）。
        try:
            pool_readout = getattr(self, "_poolEconomicsReadout", None) or {}
            discard = getattr(self, "_poolDiscardReadout", None) or {}
            snapshot["compression_economics"] = {
                **empty["compression_economics"],
                **pool_readout,
                **discard,
                "prior_ratio": getattr(self, "_poolCompressionRatio", None),
            }
        except Exception as exc:  # noqa: BLE001 - 读数失败不影响其余读数
            snapshot["compression_economics"]["last_error"] = f"{type(exc).__name__}: {exc}"
        # P1-6：注入 write-ahead 账本完整性读数——账本行是否被改/截断，
        # 恢复与审计侧从这里看，不翻文件。会话身份缺席时保留空形状。
        try:
            from neurova.core.turn_context import get_turn_session_id
            from neurova.context.injection_ledger import verifyInjections

            _ledgerSession = get_turn_session_id()
            if _ledgerSession:
                snapshot["injection_ledger"] = {
                    **empty["injection_ledger"],
                    **dict(health.get("injection_ledger") or {}),
                    **verifyInjections(_ledgerSession),
                }
        except Exception as exc:  # noqa: BLE001 - 读数失败不影响其余读数
            snapshot["injection_ledger"] = {
                **empty["injection_ledger"],
                "last_error": f"{type(exc).__name__}: {exc}",
            }
        return snapshot

    def noteRestoreVerification(self, summary: Dict[str, Any]) -> None:
        """P1-6c：恢复侧核验读数入槽（写侧是每轮 build_context 的出口落账，
        读侧是会话恢复时的字节级比对——两边在同一条健康读数上汇合）。"""
        slot = self._contextHealthSlot("injection_ledger")
        for key in ("restore_match", "restore_seq", "restore_rows"):
            if key in summary:
                slot[key] = summary[key]

    def _foldedHashes(self) -> set:
        """折叠侧登记的已覆盖 hash 全集（覆盖闭合对账的**唯一**事实源）。

        取折叠缓存各槽 `covered` 的并集 —— 池不另存一份（教义第 6 条），
        读数时作为入参交给池的层索引读面。
        """
        cache = getattr(self, "_window_compaction_cache", None) or {}
        folded: set = set()
        for slot in cache.values():
            folded |= set((slot or {}).get("covered") or ())
        return folded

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

    def _resolveTurnSessionId(self) -> Optional[str]:
        """本轮会话身份的**唯一回落链**（房间 → 构造期显式覆盖 → 每轮单源）。

        T-03b（Issue #90 工单 §4bis）的根因不是"漏传一个参数"，而是装配入口
        **造了第二条身份通道却全空**：构造期不传 session_id、`build_context`
        无该形参、`chat_room_id` 又只在协作轮非空 —— 三条通道全空，键便恒退化为
        `direct`，两个普通单聊会话共用一条折叠摘要（探针 P2 形状一）。

        而本轮的会话身份一直存在：`ChatPipeline` 每轮经 `set_request_identity`
        把它写进 `core.turn_context` 的 ContextVar（`agent.current_session_id`
        即其读取契约名，后链的幂等键与落盘 session 都在用它）。所以这里只做一件事：
        **读那份已在跑的单源**，不新增第二条身份存储（修复教义第 6 条）。

        回落链次序不可换（每条都对应一个真实入口）：

        1. `_turn_room_id`：协作轮的房间身份（群轮身份更具体，由
           `build_context(chat_room_id=...)` 写入）；
        2. `_session_id`：构造期显式覆盖 —— 测试与运维的显式入口，语义是"就按这个来"；
        3. `self._agent.current_session_id`：每轮身份单源（深模块经 `agent_ref` 访问，
           遵守 AGENTS.md §3；**不新增第二条身份存储**）；
        4. 全缺 → `None`（调用方落 `direct` 并计数，不静默）。

        刻意**不**给 `build_context` 加 `session_id` 形参：那会与第 3 条并存成两份
        定义（修复教义第 6 条），掩盖入口真正缺的是"读单源"而不是"少个参数"。
        """
        room = getattr(self, "_turn_room_id", "") or ""
        if room:
            return room
        explicit = getattr(self, "_session_id", None)
        if explicit:
            return explicit
        # 经 agent_ref 读本轮身份（深模块依赖注入，AGENTS.md §3）。
        # 异步边界：本方法只在装配的同一条 task 内被调用（`build_context`
        # 与其同步子步骤），不在发后不管的协程里读——ContextVar 跨 task 会
        # 指向别的轮。
        # `__new__` 直构路径（测试/工具）没有 `_agent`：按"无身份"处理并计数，
        # 而不是让身份推导在这条路径上抛异常（那是判据被绕过）。
        agent = getattr(self, "_agent", None)
        turn_session = getattr(agent, "current_session_id", None) if agent is not None else None
        # 契约类型是字符串（真 Agent 的 `TurnState.current_session_id` 即
        # `str(get_turn_session_id() or "")`）。非字符串（测试替身、未装配的
        # 占位对象）一律视为"本轮无身份"，不让它渗进缓存键与池归属。
        if not isinstance(turn_session, str):
            turn_session = ""
        # 显式 `direct` 也是合法身份（某些调用方就用它当会话名），但空串不算。
        return turn_session.strip() or None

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

    def _noteIdentitylessTurn(self) -> None:
        """无身份轮的可见性（计数 + 首次 warning），读数并入健康面。

        读数槽与写入面与 `_recordTurnIdentity` **同源**（同为
        `_contextHealthSlot("turn_identity")`）：两处各写一份字段名就是第二份
        读数口径，消费方读到的计数会与 `last_key` 对不上。
        """
        record = self._contextHealthSlot("turn_identity")
        record["identityless"] = int(record.get("identityless") or 0) + 1
        if not record.get("last_error"):
            record["last_error"] = (
                "IdentitylessTurn: 本轮无会话身份（`_turn_room_id` / 构造期 session_id / "
                "`agent.current_session_id` 全空），折叠摘要共槽 direct"
            )
            logger.warning(
                "本轮无会话身份（`_turn_room_id` / 构造期 session_id / "
                "`agent.current_session_id` 全空），折叠摘要共槽 direct —— "
                "静默共用槽即 T-03b 缺陷的形态，此处点名以便发现身份链路断了"
            )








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

    def _analyze_user_emotion(self, user_input: str) -> Optional[Dict[str, Any]]:
        """分析用户情感并更新长期情感状态机

        根因修复（三处断链）:
        1. 原实现 analyze() 未传 update_state=True → EmotionHubEngine 的 17 情感
           状态机从不累积，长期情感倾向永远为空；
        2. EmotionAnalyzer() 用默认 agent_id="default" → 多 agent 情感状态互相污染；
        3. 返回的分数字典没有 "label" 键，注入点 get("label", "neutral") 恒为 neutral。
        P1-D: 状态流统一经由 EmotionConductionManager（此前零调用骨架），
        使其统计/历史/共情融合能力在主流程中真实生效。
        """
        try:
            from neurova.cognitive_layers.emotion_context_layer.emotion_conduction import (
                get_emotion_conduction_manager,
            )

            agent_id = str(getattr(getattr(self._agent, "config", None), "agent_id", "default") or "default")
            manager = get_emotion_conduction_manager(agent_id)

            # 补课 7：注入 EmotionModule 语义分析器（主分析源收敛，消除
            # hub 关键词表"好"字效应）；memory_manager 缺失自动走 hub 兜底
            memory_manager = getattr(self._agent, "memory_manager", None)
            emotion_module = getattr(memory_manager, "emotion_module", None) if memory_manager else None
            if emotion_module is not None:
                manager.set_emotion_module(emotion_module)

            turn_scores = manager.analyze_text_emotion(user_input)
            if turn_scores:
                manager.update_emotional_state(turn_scores)

            # 本轮主导情感（argmax 分数）
            turn_label = max(turn_scores.items(), key=lambda kv: kv[1])[0] if turn_scores else "neutral"
            turn_intensity = float(turn_scores.get(turn_label, 0.0)) if turn_scores else 0.0

            if not turn_scores:
                # 无情感关键词：仅当长期状态机已有倾向时才注入（纯中性且无历史
                # 时返回 None，避免每轮注入噪音——与旧注入频度契约兼容）
                dominant = manager.get_dominant_emotion()
                if not dominant:
                    return None
                style = manager.apply_emotion_to_style()
                return {
                    "label": "neutral",
                    "intensity": 0.0,
                    "scores": {},
                    "long_term_dominant": dominant,
                    "tone": style.get("tone", "neutral"),
                }

            # 长期状态（状态机已随 update 更新）
            dominant = manager.get_dominant_emotion()
            style = manager.apply_emotion_to_style()

            return {
                "label": turn_label or "neutral",
                "intensity": turn_intensity,
                "scores": turn_scores,
                "long_term_dominant": dominant,
                "tone": style.get("tone", "neutral"),
            }
        except Exception as e:
            logger.debug("情感分析跳过: %s", e)
            return None

    def _collect_pending_questions(self, limit: int = 2) -> list:
        """收集待探索问题注入上下文（注入即 mark_asked 进入冷却，防止重复打扰）

        根因修复: QuestionQueueManager 此前零调用——生成的永无出口。

        E3 移交清偿（教义第 5 条）：本收割点是问题队列的**真消费方**（每轮
        构建上下文时先于管线出队点得手），动机调制必须接在这里才约束真实
        提问频率。与 `post_chat_pipeline._step_proactive_question` 同一口径：
        复用同一个 `resolveMotivationQuestionInterval` 纯函数与常量表（严禁
        第二套逻辑），强度经 `MotivationLedger.snapshot()` 既有口径读取；
        无账本不调制。跨轮记账 `_lastProactiveAskAt` 挂本实例——orchestrator
        由 Agent 构造并随其长驻，与管线侧记账互不覆盖（两处闸门各管各的
        消费点，队列冷却仍由 QuestionQueueManager 统一管）。
        """
        import time as _time

        qm = getattr(self._agent, "question_queue_manager", None)
        if not qm:
            return []
        now = _time.time()
        # 动机调制闸门（与出队点同口径）：低强度 → 拉长最小收割间隔
        intensity: Optional[float] = None
        ledger = getattr(self._agent, "intrinsic_motivation", None)
        if ledger:
            try:
                drives = ledger.snapshot().get("drives", {})
                intensity = (
                    float(drives.get("purpose", {}).get("intensity", 0.5))
                    + float(drives.get("autonomy", {}).get("intensity", 0.5))
                ) / 2.0
            except Exception as e:  # noqa: BLE001 - 取数失败不阻断收割主链
                logger.debug("动机强度读取失败，本轮跳过收割调制: %s", e)
                intensity = None
        from neurova.post_chat_pipeline import resolveMotivationQuestionInterval

        min_interval = (
            resolveMotivationQuestionInterval(intensity) if intensity is not None else 0.0
        )
        if now - getattr(self, "_lastProactiveAskAt", 0.0) < min_interval:
            logger.debug(
                "动机调制: 收割点强度 %.3f，最小收割间隔 %.0fs 未到，本轮不收割待探索问题",
                intensity if intensity is not None else -1.0,
                min_interval,
            )
            return []
        items = []
        try:
            for q in qm.get_pending_questions()[:limit]:
                items.append({"id": q.id, "content": q.content})
                qm.mark_asked(q.id)
            if items:
                self._lastProactiveAskAt = now
        except Exception as e:
            logger.debug("收集待探索问题跳过: %s", e)
        return items

    def init_context_system(self):
        """初始化上下文系统（UnifiedContextInjector + ContextBuilder）

        在 Agent.__init__() 中调用，创建上下文构建器和统一注入器。
        """
        # 创建统一上下文注入器（如果记忆模块可用）
        unified_injector = None
        if self.memory_manager:
            # 教训注入的开关就是这个身份：不传则 _build_metacog_lessons 恒不执行，
            # 自模型每 10 轮落的教训只进台账、不改下一轮行为。身份取不到真串时
            # 维持不注入（MagicMock 测试替身不得被当成真实 agent_id 建台账连接）。
            _metacog_id = getattr(self._agent.config, "agent_id", None)
            unified_injector = UnifiedContextInjector(
                memory_manager=self.memory_manager,
                growth_log_manager=self.growth_log_manager,
                question_queue_manager=getattr(self._agent, "question_queue_manager", None),
                token_budget=TokenBudget(max_total=16000),
                enable_cache=True,
                enable_compression=True,
                show_empathy=getattr(self._agent.config, "show_empathy", True),
                metacog_agent_id=_metacog_id if isinstance(_metacog_id, str) and _metacog_id else None,
            )
            # 生命周期要在唯一的装配点跑一遍：`on_initialize` 承载三条 context.* 订阅，
            # 不调它，注入器就只是"构造出来了但请求面没人接"的半成品（本批之前即使
            # 去掉 async 误标也仍是这形态——全仓无人调 initialize()）。
            unified_injector.initialize()
            logger.info("Agent %s: UnifiedContextInjector 已启用 (16K tokens)", self.config.name)

        # 创建上下文构建器（如果有 unified_injector 则使用增强模式）
        self._agent.context_builder = ContextBuilder(
            config={},
            unified_injector=unified_injector,
        )
        # 记住本实例建出来的注入器：它 `initialize()` 过，即在**全局总线**上挂了三条
        # bound method 订阅。不把句柄留住，关停链就只能看着它在总线上钉着整张对象图
        # （受保护子集每档建一次 app、内存单向 +230MB 的那条）。
        self._unifiedInjector = unified_injector

    def shutdownContextSystem(self) -> int:
        """拆掉 `init_context_system()` 建出的东西，返回释放的订阅条数。

        与 `init_context_system` 成对；由 agent 关停链调用。为什么退订要在这里做而不是
        留给 GC：总线上存的是 handler 本体，bound method 持有 `self`，只要不退订，
        注入器连同它背后的记忆管理器、上下文池就永远是活引用（实测每轮 230MB 原生内存
        不归还，`tracemalloc` 只看到不到 1MB —— 那部分是 onnxruntime 的原生内存）。
        """
        injector = self._unifiedInjector
        self._unifiedInjector = None
        if injector is None:
            return 0
        # `stop()` 只认 RUNNING 态，而本处注入器只 `initialize()` 过（INITIALIZED）——
        # 直接调 stop() 会打一条 "not running" 且**什么都不做**，订阅照样留着。
        # 故按订阅面本身退订：这是同一个方法，不新造第二个退订口。
        return injector.unsubscribeAllEvents()

    def _liveConstitutionRulesText(self) -> str:
        """无会话快照（无状态调用）时的宪法规则活值。

        E2（四域审计 2026-11-18）：与冻结路径共用同一编译单源
        （constitution_persistence.compileConstitutionRulesSection）——快照与
        活值两条路读同一份规则 JSON、同一套有界渲染，不造第二套口径。
        """
        from neurova.api.endpoints.constitution_persistence import (
            compileConstitutionRulesSection,
        )
        from neurova.context_pool import identityStrings

        return compileConstitutionRulesSection(identityStrings(self._agent)[0])

    def _livePersonalityTraitsText(self) -> str:
        """无会话快照（无状态调用）时的人格特质活值。

        E4（四域审计 2026-11-18）：与冻结路径共用同一编译单源
        （personality_persistence.compilePersonalityTraitsSection）。
        """
        from neurova.api.endpoints.personality_persistence import (
            compilePersonalityTraitsSection,
        )
        from neurova.context_pool import identityStrings

        return compilePersonalityTraitsSection(identityStrings(self._agent)[0])

    # ══════════════════════════════════════════════════════════════
    # 上下文构建
    # ══════════════════════════════════════════════════════════════

    async def build_context(
        self,
        user_input: str,
        tool_memory_result: Optional[Dict] = None,
        auto_execute_result: Optional[Dict] = None,
        tool_decision: str = "do_not_execute",
        experience_items: Optional[list] = None,
        relevant_memories: Optional[list] = None,
        session_context: Optional[list] = None,
        crystallized_patterns: Optional[list] = None,
        voice_context: Optional[Dict] = None,
        citation_registry: Optional[Any] = None,
        chat_collab: bool = False,
        chat_room_id: str = "",
        chat_channel_group: bool = False,
        chat_channel: str = "",
        chat_group_id: str = "",
        retrieval_guidance: Optional[str] = None,
        # P1-6c：/replay 重放悬空轮时钉住的账本字节级视图（信封+输入）。
        # 提供时直接作为末条 user 消息，不重新推导信封（模型看到的与崩溃前一致）。
        pinned_view: Optional[str] = None,
    ) -> List[Dict]:
        """构建完整的 LLM 上下文（Phase 2-5）

        Args:
            user_input: 用户输入
            tool_memory_result: ToolMemory 检索结果（Phase 0）
            auto_execute_result: 肌肉记忆自动执行结果（含 status/result/error）
            tool_decision: 工具决策状态（auto_executed/timeout/failed/suggest/do_not_execute）
            experience_items: 经验检索结果（Phase 0.5）
            relevant_memories: 记忆检索结果（Phase 1）
            session_context: Session 文件提取的最近对话上下文（B3修复）
            crystallized_patterns: 结晶经验检索结果（认知图谱 PatternCrystallizer）
            voice_context: 语音上下文（ASR 元数据、情感分析等）
            citation_registry: P0#5 本轮引用句柄表（CitationRegistry）——注入
                记忆/知识时把长 UUID 压缩为 m1/k1 句柄；None 保持旧全 id 格式
            retrieval_guidance: 本轮检索侧受控指引（W4 歧义澄清）——挂在注入
                块首、随信封同受预算管辖；空则不注（D4 甲案：动态检索文本不进 system 行）

        Returns:
            上下文消息列表，可直接传给 LLM
        """

        from neurova.context_pool import ContextInput, ContextSource

        # SC-6：折叠后召回率读数的回合轴——每轮 build_context 推进一次；
        # 折叠事件（_noteFoldRecallEvent）与抽屉命中（semantic_drawer 埋点）
        # 都以本回合序记账，聚合面据此判"N 轮内"。fail-open：账本故障不阻断建图。
        try:
            from neurova.context.budget_report import noteContextTurn

            noteContextTurn(self._resolve_window_cache_key())
        except Exception:  # noqa: BLE001 - 读数账本故障不阻断建图
            pass

        # 构建工具描述
        tools_desc = await self.get_tools_description()

        # Phase 2: 构建系统提示——P1-4 处理器管线化（十轴专项·轴1）
        # 段序/跳过条件/文本与原手工 append 序列字节一致（默认注册表见
        # processor_pipeline.defaultSystemPipeline：identity→time→rules→
        # workspace_docs→skill_catalog→self_model；identity 冻结快照优先、
        # 无快照活值兜底）。插件经 pipeline.register(SystemSectionSpec(...))
        # 注入新段，不再改本方法。
        # P0-1/P0-3 防漂移钉：主链经默认处理器的 workspace_docs/skill_catalog
        # 段仍接 _workspace_docs_section() 与 _skill_catalog_section() 单源
        # helper（与 build_system_prompt 同源），双路径各自拼装的漂移不得重演。
        from neurova.context.processor_pipeline import defaultSystemPipeline

        _system_assembly = defaultSystemPipeline().assemble(self)
        system_instructions = _system_assembly.instructions
        for _failure in _system_assembly.failures:
            # 失败隔离留痕：单处理器失败不阻断装配，但必须诚实暴露。
            logger.warning("系统段处理器失败(不阻断装配): %s", _failure)

        # 使用配置的行为规则
        behavior_rules = list(self.config.behavior_rules or [])
        developer_instructions = list(behavior_rules)
        if tools_desc:
            developer_instructions.append(tools_desc)

        # N6：只读常驻面预算报告挪到窗口装配后记（见下方 recordContextBudget）——
        # 分桶读数要的是**当轮真实窗口载荷**，此处尚不可得。

        # Phase 2.5: 分析用户输入的情感状态（并更新长期情感状态机）
        agent_emotion = self._analyze_user_emotion(user_input)

        # Phase 2.8: 收集反思日志（P0a/P3 效力闭环：分层选择 ≤3 条 + 注入即
        # applied + 轮次痕迹。消费方式：经 context pool 无损归档，由语义召回
        # 按相关性取回——不再作为截断 system 行恒定直注）
        reflection_logs: list = []
        try:
            selected = select_reflection_logs(self.growth_log_manager)
            if selected:
                reflection_logs = [
                    {
                        "id": l.id,
                        "lesson": (l.insights[0] if l.insights else l.content) or l.title,
                        "title": l.title,
                        "reflection_type": l.type.value,
                        "status": l.status.value,
                    }
                    for l in selected
                ]
                # D5（B6-11）：**不再在选中那一刻记账**。能否到模型面前要过池的
                # 相关性门槛与信封压缩两层，账目记在这里就是幻影注入（实测：无关
                # 输入下 status=applied、痕迹里有 id，而视图里一行 [反思] 都没有）。
                # 候选项在此登记，记账统一落在装配出口 `_finishContext`。
                self._turnReflectionCandidates = list(selected)
        except Exception as e:
            logger.debug("反思日志获取跳过: %s", e)

        # Phase 3: 构建 ContextInput → ContextCollector → 候选池
        # session_context 包含完整的 user+assistant 历史（优先使用）
        # conversation_history 只有 user 消息且不更新（仅作 fallback）
        # P1-7：repair 配对完整性
        # 审计⑦：repair 必须在视图重建（剥 tool_calls）之后——先 repair 会在
        # tool_calls 在场时判"配对完整"保留 role:"tool"，随后重建剥掉
        # tool_calls → 孤儿 tool 消息直发 LLM（provider 400）。
        # 顺序：先重建 → repair 兜剥字段的残留 → 发模型。
        if session_context is not None:
            conversation_context = list(session_context)
        else:
            conversation_context = list(
                {"role": m["role"], "content": m["content"]} for m in (self.conversation_history or [])
            )

        # D5（B6-11）：本轮"对话原文"（当轮输入 + 会话历史）在此登记一次，供装配
        # 出口的进视图判定刨除（信封被整封弃掉时末条消息就是裸用户输入，历史窗口
        # 更是用户往轮原话——不刨就会把"用户提过"记成"教训进过视图"）。来源取
        # 本处**已算出的**那两份，不另推一份口径。
        from neurova.context.reflection_view import authoredTexts

        self._turnAuthoredTexts = authoredTexts(user_input, conversation_context)

        logger.info(
            "[CTX_TRACE] conversation_context=%d msgs, session_context_provided=%s",
            len(conversation_context),
            bool(session_context),
        )

        # 构建工具记忆上下文（包含执行状态）
        tool_memory_context = dict(tool_memory_result) if tool_memory_result else {}
        if auto_execute_result:
            tool_memory_context["auto_execute_result"] = auto_execute_result
        tool_memory_context["tool_decision"] = tool_decision

        if self.use_pool and self.context_pool:
            # ════════════════════════════════════════════════════════
            # 归档层（无损活水）：把可复用的上下文沉淀进池
            # 池 = 永久归档（不 clear、不驱逐、不裁剪），视图按需调取。
            # 目标：① 省 token（无关归档不进视图）② 永不丢失 ③ 缓存命中
            # ════════════════════════════════════════════════════════

            # P0-2：本轮作用域——归档那一刻就要随内容落进 metadata。
            # 读侧 `filter_by_scope` 的唯一判据是 `metadata["chat_scope"]`（缺失则
            # 退到 session_id 前缀，再缺则恒判 direct）→ 写入侧不打标，闸口形同虚设。
            # 与记忆侧共用 `scope_tag_for_turn`（单源），群轮 = room:<房间 id>。
            from neurova.collaboration.memory_scope import scope_tag_for_turn

            self._turn_collab = bool(chat_collab)
            self._turn_channel_group = bool(chat_channel_group)
            self._turn_channel = chat_channel or ""
            self._turn_channel_chat_id = chat_group_id or ""
            # 作用域只认**房间**：单聊轮必须是 direct，把会话 id 当房间会当场破坏隔离。
            self._turn_room_id = chat_room_id or (self._session_id or "")
            turn_scope = scope_tag_for_turn(
                collab=self._turn_collab, room_id=self._turn_room_id,
                channel_group=getattr(self, "_turn_channel_group", False),
                channel=getattr(self, "_turn_channel", ""),
                chat_id=getattr(self, "_turn_channel_chat_id", ""),
            )
            # T-03b 第二命中点：改前这里是 `chat_room_id or self._session_id or None`
            # ——非协作轮把 None 写进池归属，连带条目 metadata["session_id"] 缺失、
            # query() 的本会话优先排序退化、写穿台账的 session 列为 NULL。
            # 归属与缓存键必须取**同一条**回落链（`_resolveTurnSessionId`），
            # 各写一份就是第二份身份口径（教义第 6 条）。
            turn_session = self._resolveTurnSessionId()
            self._recordTurnIdentity(turn_session)

            # 池的唯一写入咽喉据此给**全部**写入方打作用域（含 swarm/voice/
            # 摘要回写等旁路）——写入侧单点接线，读侧闸口才有据可判。
            self.context_pool.turn_scope = turn_scope
            self.context_pool.session_id = turn_session

            # P2-5：降级不粘死——上一轮装配失败的部件在本轮重试一次。摘要器是
            # 唯一会被"装配失败"永久关掉的 LLM 能力（`_build_window_summarizer`
            # 闭包读 `pool._summarizer`，为 None 时窗口摘要链路整条停摆），故在
            # 真·每轮构建路径上重试；成功即恢复，读数同步转 enabled。
            self._retryContextAssemblies()

            # B4/003：本轮全部归档收进**一次事务**（判据 A2，规格 D8）。
            # 事务边界就是"本轮归档调用"——批内条目在批结束时一次提交，不做
            # 异步/后台缓冲刷盘（那会把崩溃窗口内的内容连同"已归档"的承诺一起丢）。
            with self.context_pool.archiveBatch():
                # 归档对话轮次（老轮次可被后续语义召回 → 对话永不丢失）
                # P1-1①：写入侧打标 + tool 结果以 TOOL_CALL 源归档（带 pairs_with）
                self._archive_conversation_to_pool(conversation_context)

                # 归档记忆（作用域由池的写入咽喉统一打标，见 pool.turn_scope）
                for memory in relevant_memories or []:
                    if isinstance(memory, dict):
                        content = memory.get("content", str(memory))
                    else:
                        content = str(memory)
                    self.context_pool.add_context(ContextInput(source=ContextSource.MEMORY, content=content))

                # 归档经验（D1 收敛：与结晶产物按内容键去重，结晶优先）
                for tag, content, prio in dedupe_experience_sources(experience_items, crystallized_patterns):
                    self.context_pool.add_context(
                        ContextInput(source=ContextSource.EXPERIENCE, content=f"{tag}{content}", priority=prio)
                    )

                # 归档反思日志（持久教训，可被语义召回）。2026-09-15 P3：归档
                # 全文教训+标题（无损池契约，受 draw 预算按相关性取回）；正文不再
                # 截断、也不再作为 system 行恒定直注（旧直注在下方"本轮产物"块删除）。
                for log in reflection_logs:
                    full = f"{log.get('lesson', str(log))}（{log.get('title', '')}）"
                    self.context_pool.add_context(
                        ContextInput(source=ContextSource.REFLECTION, content=full)
                    )

            # ════════════════════════════════════════════════════════
            # 视图层（按需调取 + 稳定前缀）
            # 顺序设计（缓存友好）：
            # [固定 system 前缀] → [对话窗口 append-only] →
            # [语义调取块] → [本轮瞬态] → [当前输入]
            # 调取块变化只影响尾部，不破坏前缀缓存。
            # ════════════════════════════════════════════════════════

            # 1. 固定 system 前缀（每轮字节级一致 → 前缀缓存命中）
            context: List[Dict] = []
            for instruction in system_instructions:
                context.append({"role": "system", "content": instruction})
            for instruction in developer_instructions:
                context.append({"role": "system", "content": instruction})

            # 2. 对话窗口（原始时序，append-only）
            # 修2（2026-09-09）：token 预算压缩——折叠发生在归档之后，
            # 被折叠消息原文已入池、可经 [历史回忆] 语义召回（零丢失）。
            # 审计⑦：视图重建剥 tool_calls/tool_call_id（只保留 role+content），
            # 先重建后 repair——残留 role:"tool" 此处转 user 注记，协议合法
            window_budget = self._effectiveWindowBudget(
                self._compute_window_budget(
                    system_instructions, developer_instructions, tools_desc
                )
            )
            # D4 甲案：窗口与信封共享同一个视图额度，因此**窗口侧先为信封留出保留额度**
            # ——否则窗口会把额度吃满，信封只能拿到负数被压成空串，检索产物静默消失。
            # 保留额度 = 信封额度下限（外壳 + 必然要放的部分）；召回内容按剩余额度取。
            envelope_reserve = self._ENVELOPE_MIN_TOKENS
            window_msgs = await self._apply_window_budget(
                conversation_context,
                max(0, window_budget - envelope_reserve),
                cache_key=self._resolve_window_cache_key(),
            )
            # microcompact（Anthropic context editing 对齐，2026-09-10）：
            # 保留最近 3 个工具结果原文，更早的替换为占位指针（池归档无损、
            # 可凭 [历史回忆] 召回）。工具输出通常占窗口大头，先清它比折叠
            # 对话文本收益最大且不破坏轮次结构。
            try:
                window_msgs = self._clear_old_tool_results(
                    window_msgs,
                    model_window_tokens=self._resolve_auto_compact_hard_limit(),
                )
            except Exception as e:  # noqa: BLE001 - 清除失败不阻断
                logger.debug("工具结果占位清除跳过: %s", e)
            # T-10d（工单 §11.5）：**在 repair 之前**观测重建产出的配对合法性。
            # 放 repair 之后计数恒为 0（它把孤儿 tool 行就地转成 user 注记），
            # 那是一条第 2 条禁止的"恒真判据"—— repair 是通用兜底，它会静默
            # 修好缺陷，而"重建有缺陷"这件事必须仍然可见。
            self._recordToolTurnReadout(window_msgs)
            try:
                from neurova.context.recovery import repair_tool_turns

                window_msgs = repair_tool_turns(window_msgs)
            except Exception as e:  # noqa: BLE001 - 修复故障不阻断上下文构建
                logger.debug("tool-turn 修复跳过: %s", e)
            # 行数按**实际发给模型**的形状刷新：与上段的配对读数各记一处，
            # 「重建产出合法」与「最终视图合法」因此可分，不是同一份账抄两遍。
            self._refreshToolRows(window_msgs)

            # N6：只读常驻面预算报告（不改写 prompt；路径见 /v1/context/budget）。
            # 在窗口装配后记：payload_buckets 分桶吃**当轮真实窗口载荷**
            # （window_msgs），并带当前模型的溢出保证金（B 卡合流口径）。
            try:
                from neurova.context.budget_report import recordContextBudget

                from neurova.context_pool import identityStrings as _identityStrings

                agent_id = _identityStrings(self._agent)[0] or "default"
                recordContextBudget(
                    str(agent_id or "default"),
                    {
                        # P1-4：命名段单源取自管线装配台账（含空段原值，与旧
                        # `xxx or ""` 口径一致）；behavior_rules/tools 两键
                        # 不在管线范围，维持原样。
                        **_system_assembly.sections,
                        "behavior_rules": "\n".join(str(x) for x in behavior_rules),
                        "tools": tools_desc or "",
                    },
                    messages=window_msgs,
                    model_id=str(getattr(self.config, "llm_model", "") or ""),
                )
            except Exception as budget_err:  # noqa: BLE001 - 观测面故障不阻断上下文
                logger.debug("常驻上下文预算记录失败: %s", budget_err)
            # 视图装配保留协议契约字段（含工具寻址字段）：`tool_call_id` / `name`
            # / `tool_calls` 被裁掉时，`_tool_placeholder` 的硬地址指针恒为空、
            # `repair_tool_turns` 也把完整的 tool 轮误判成孤儿转成 user 注记——
            # "凭 tool_call_id 直取归档原文"这条承诺在 pool 分支不可能成立（P2-4）。
            for msg in window_msgs:
                context.append({key: value for key, value in msg.items() if value is not None})

            # 3. 本轮检索产物（不经抽屉门槛——它们由上游检索链按当前
            # 查询专门检索，是"本轮相关"的定义本身；同时已归档供未来召回）
            #
            # D4 甲案（审计 P2-8）：这类**动态检索文本**不再以 `system` 行直注。
            # 理由两条（审计 §10.1 的裁决依据）：①`system` 行不在窗口预算管辖内
            # （窗口预算只覆盖对话消息），是唯一无上限的注入面；②`system` 角色
            # 权重最高且落在免疫句覆盖范围之外，而知识底座已接入外部来源。
            # 现在一律收进末条 user 消息的 <system-reminder> 信封，并与对话窗口
            # 同口径受 `compress_envelope` 确定性淘汰。
            blocks: Dict[str, list] = {
                "memories": [],
                "lessons": [],
                "experience": [],
                "emotion": [],
                "tooling": [],
                "history": [],
            }
            # E5：池分支补元认知教训注入——此前 lessons 只走非池分支
            # （builder → injector），生产主链路（use_pool=True）吃不到反思教训。
            # 经 `_unifiedInjector.buildMetacogLessons()` 复用同一选取逻辑
            # （≤3 条、过期不注，不造第二套）；注入形态与池内其他系统提醒一致
            # （<lessons> 信封块，受信封预算与压缩淘汰管辖）。
            _poolInjector = getattr(self, "_unifiedInjector", None)
            if _poolInjector is not None:
                _lessonsText = _poolInjector.buildMetacogLessons()
                if _lessonsText:
                    blocks["lessons"].append(_lessonsText)
            window_hashes = {
                ContextInput.compute_hash(ContextSource.CONVERSATION, msg["content"])
                for msg in window_msgs
            }
            injected_hashes = set(window_hashes)
            # 本轮刚折叠的消息当轮不召回（freshness 高分会立即命中，折叠白做）；
            # 下轮起窗口已滑走，恢复正常语义召回（连续性闭环）
            injected_hashes |= getattr(self, "_last_folded_hashes", set()) or set()
            for memory in relevant_memories or []:
                content = memory.get("content", str(memory)) if isinstance(memory, dict) else str(memory)
                injected_hashes.add(ContextInput.compute_hash(ContextSource.MEMORY, content))
                # P2-2 收口：携带溯源标记（模型可引用/归因；无标识字段格式不变）
                # P0#5：citation_registry 在场走句柄格式（m1/k1）
                try:
                    from neurova.memory.citation import render_memory_line

                    blocks["memories"].append(render_memory_line(memory, registry=citation_registry))
                except Exception:  # noqa: BLE001 - citation 失败退回旧格式
                    blocks["memories"].append(f"[记忆] {content}")
            for experience in experience_items or []:
                content = experience.get("content", str(experience)) if isinstance(experience, dict) else str(experience)
                injected_hashes.add(ContextInput.compute_hash(ContextSource.EXPERIENCE, content))
                blocks["experience"].append(f"[经验] {content}")
            for pattern in crystallized_patterns or []:
                content = pattern.get("content", str(pattern)) if isinstance(pattern, dict) else str(pattern)
                crystallized_content = f"[结晶经验] {content}"
                injected_hashes.add(ContextInput.compute_hash(ContextSource.EXPERIENCE, crystallized_content))
                blocks["experience"].append(f"[经验] {crystallized_content}")
            for question in self._collect_pending_questions():
                blocks["tooling"].append(f"[待探索问题] {question['content']}")

            # 4. 跨轮语义调取块：从归档池按当前输入召回**历史**相关内容
            # 排除已注入条目（窗口 + 本轮产物），只召回往轮归档
            # 审验闭环（2026-09-10）：draw 侧预算与窗口剩余空间联动——
            # 否则窗口折叠省下的 token 会被 draw 召回加倍吃回（实测
            # prompt 65920：draw 29 条归档撑爆）。固定前缀不占 draw 预算
            # （drawer 是池归档的独立额度）。
            # 单源额度：抽屉与信封共用**同一个**剩余额度。二者各留一份额度时，
            # 抽屉会按自己的份额取回内容、信封再按自己的份额把它们丢掉——
            # 表现形态就是"召回了但视图里没有"，即检索产物静默消失（教义第 2 条）。
            # 单源：与信封额度同一个 `_retrievalBudget`（改前此处与信封处各写一份公式）。
            # B6-9：本轮额度经**入参**透传（改前是 `drawer.max_tokens = ...` 就地改写
            # 构造期字段——同一字段在不同时刻含义不同，且下一轮忘了写就沿用上一轮的值）。
            try:
                retrievalBudget = self._retrievalBudget(
                    window_budget, window_msgs, blocks, user_input
                )
            except Exception as e:  # noqa: BLE001 - 预算联动失败不阻断召回
                logger.debug("draw 预算联动跳过: %s", e)
                retrievalBudget = None
            # 输入通道：纯输入锚（B10 泄漏解法——近轮话题条目在此通道过不了
            # 0.65 门槛，泄漏物理切断）。抽屉对 need 只编码一次。
            # 预算拆分（B10 双通道）：近轮通道占召回额度的 30%，输入通道用
            # 其余——两通道合计不超过召回额度，信封才装得下（compress_envelope
            # 不丢历史；实测超额时整个 history 块被丢）。
            recentBudget = (
                int(retrievalBudget * self._RECENT_CHANNEL_BUDGET_SHARE)
                if (self._dualChannelEnabled() and retrievalBudget)
                else 0
            )
            inputBudget = max(0, retrievalBudget - recentBudget) or None
            drawn_contexts = self.context_pool.draw(
                need=user_input, budget_tokens=inputBudget
            )
            # B10 解法·近轮通道：短输入时任务语境经此受控召回——高门槛
            # （0.75）、[近轮相关] 标注。
            recent_contexts: List = []
            if recentBudget:
                # 无召回额度（窗口超支 → retrievalBudget 为空/非正）时近轮通道
                # 不召回——否则 draw 回落 max_tokens 会把全池吸进信封、整块
                # history 被 compress_envelope 丢弃（实测 12 条全吸 → history 空）。
                recentAnchor = self._buildRecentTurnsAnchor(window_msgs)
                if recentAnchor:
                    recent_contexts = self.context_pool.draw(
                        need=recentAnchor,
                        budget_tokens=recentBudget,
                        relevance_floor=self._RECENT_CHANNEL_FLOOR,
                        update_turn_memo=False,
                    )
            # 会话作用域隔离：旁路"历史回忆"召回同样过滤——单聊/非协作仅见 direct（仍跨普通
            # 会话召回），排除任何房间归档；群轮见 direct + 本群。chunk 归属由 metadata.session_id
            # 的 project_ 前缀判定（与长期记忆同规则）。
            from neurova.collaboration.memory_scope import filter_by_scope
            drawn_contexts = filter_by_scope(
                drawn_contexts,
                lambda c: getattr(c, "metadata", None) or {},
                collab=chat_collab,
                room_id=chat_room_id,
                channel_group=chat_channel_group,
                channel=chat_channel,
                chat_id=chat_group_id,
            )
            recent_contexts = filter_by_scope(
                recent_contexts,
                lambda c: getattr(c, "metadata", None) or {},
                collab=chat_collab,
                room_id=chat_room_id,
                channel_group=chat_channel_group,
                channel=chat_channel,
                chat_id=chat_group_id,
            )
            # B10 近轮通道只召回**任务内容**（会话/记忆/经验/工具），不召回
            # 反思与情感——它们有各自的注入与记账路径（D5 作者身份判据）；
            # 否则用户在近轮说过的教训原文会经此通道把同文反思带进视图、
            # 被记成 applied（反射记账用例的泄漏形态）。
            recent_contexts = [
                d
                for d in recent_contexts
                if getattr(d, "source", None)
                not in (ContextSource.REFLECTION, ContextSource.EMOTION)
            ]
            logger.debug("ContextPool.draw() 调取 %s 条归档", len(drawn_contexts))
            # C5：lost-in-the-middle 位置缓解（默认关）——抽屉输出序即 rank 序
            # （不造第二份打分），两端发牌把最优置首、次优置尾、最弱居中；
            # 关闭时恒等映射零漂移，缓解失败按原序装配（fail-open）。
            try:
                from neurova.context.position_strategy import (
                    applyLostInMiddleMitigation,
                    isLostInMiddleEnabled,
                )

                if isLostInMiddleEnabled():
                    drawn_contexts = applyLostInMiddleMitigation(drawn_contexts)
            except Exception:  # noqa: BLE001 - 位置缓解失败不影响装配
                logger.debug("位置缓解跳过（按原序装配）", exc_info=True)
            for ctx in drawn_contexts:
                if ctx.hash and ctx.hash in injected_hashes:
                    continue  # 已在窗口或本轮产物中，跳过避免重复
                # 池召回一律进 <history>（D4 甲案：它是原文，池内无损可再召回；
                # 按来源打标只影响行前缀，不再影响它落在哪一块）
                blocks["history"].append(f"[历史回忆] {self._historyRowBody(ctx)}")
            for ctx in recent_contexts:
                if ctx.hash and ctx.hash in injected_hashes:
                    continue  # 已在窗口或本轮产物中，跳过避免重复
                blocks["history"].append(f"[近轮相关] {self._historyRowBody(ctx)}")

            # P1-1④：记录本视图覆盖的池 chunk hash（模型请求成功后 ack 确认已读）
            self._last_view_hashes = {
                c.hash
                for c in list(drawn_contexts) + list(recent_contexts)
                if getattr(c, "hash", None)
            }

            # 4. 本轮瞬态上下文（不入池归档，紧贴当前输入）
            # Bug C-3 修复：工具执行状态注入（仅当有实际工具结果时）
            if tool_memory_result or auto_execute_result:
                import json as _json

                tool_lines = []
                if tool_memory_result:
                    if isinstance(tool_memory_result, dict):
                        if tool_memory_result.get("tool_name"):
                            tool_lines.append(f"工具: {tool_memory_result['tool_name']}")
                        if tool_memory_result.get("result"):
                            tool_lines.append(f"结果: {tool_memory_result['result']}")
                    else:
                        tool_lines.append(f"工具记忆: {tool_memory_result}")
                if auto_execute_result:
                    if isinstance(auto_execute_result, dict):
                        tool_lines.append(f"自动执行: {_json.dumps(auto_execute_result, ensure_ascii=False)}")
                    else:
                        tool_lines.append(f"自动执行: {auto_execute_result}")
                if tool_memory_context.get("tool_decision") and tool_memory_context["tool_decision"] != "do_not_execute":
                    tool_lines.append(f"决策: {tool_memory_context['tool_decision']}")
                if tool_lines:
                    blocks["tooling"].append("[工具记忆] " + " | ".join(tool_lines))

            # 情感状态（本轮瞬态 + 长期倾向/回复基调）
            if agent_emotion:
                emotion_line = f"[情感] 用户情感: {agent_emotion.get('label', 'neutral')} (强度 {agent_emotion.get('intensity', 0.0):.2f})"
                if agent_emotion.get("long_term_dominant"):
                    emotion_line += f"；长期情感倾向: {agent_emotion['long_term_dominant']}"
                if agent_emotion.get("tone") and agent_emotion.get("tone") != "neutral":
                    emotion_line += f"；建议回复基调: {agent_emotion['tone']}"
                blocks["emotion"].append(emotion_line)

            # 语音上下文（每轮瞬态）——与 <tooling> 同槽（都是"本轮环境类"注入）
            # 行的词汇不在这里重拼：唯一实现在 voice_context_module.voiceContextLines()
            # （此前池分支与候选池分支各抄一份，标签漂移只会表现为"prompt 里悄悄少一项"）
            if voice_context:
                try:
                    from neurova.voice_context_module import voiceContextLines

                    lines = voiceContextLines(voice_context)
                    if lines:
                        blocks["tooling"].append("\n".join(lines))
                except Exception as e:
                    logger.debug("语音上下文注入跳过: %s", e)

            # P1-6c：/replay 钉住视图——重放悬空轮时使用账本里的字节级原视图
            # （信封+输入），不重新推导信封：模型看到的与崩溃前一致。
            if pinned_view:
                context.append({"role": "user", "content": pinned_view})
                return await self._finishContext(context)

            # 5. 当前用户输入最后追加，确保是 LLM 看到的最后一条 user 消息
            #
            # D4 甲案前置条件 1：pool 分支接入 `compress_envelope`。不接入的话，
            # 上面七处内容只是从 system 行**换了个位置**，仍然不受任何 token
            # 预算管辖——那种半接状态比不改更糟（预算账目更难追）。
            from neurova.context.envelope import (
                build_envelope,
                build_time_block,
                compress_envelope,
            )
            envelope_blocks = {tag: "\n".join(lines) for tag, lines in blocks.items() if lines}
            if retrieval_guidance:
                # W4：歧义指引挂在注入块首（与召回行同一信封、同一额度）
                envelope_blocks["memories"] = (
                    f"{retrieval_guidance}\n{envelope_blocks['memories']}"
                    if envelope_blocks.get("memories")
                    else retrieval_guidance
                )
            envelope_blocks["time"] = build_time_block()
            _env = build_envelope(envelope_blocks)
            if _env:
                # 信封预算 = 固定部分 + 召回额度 + 召回行前缀开销，与抽屉
                # （`drawer.max_tokens`）同一份额度（单源 `_envelopeBudget`）。
                env_budget = self._envelopeBudget(window_budget, window_msgs, blocks, user_input)
                # 压缩经济性判据（Issue #289 · 002）：池分支必须与非池分支
                # 共用同一份判据与同一份读数——只接一条 = 第二形态的
                # "视图与账本不一致"。弃封读数经 `report` 出账（不再静默）。
                from neurova.context.token_estimator import estimate_tokens

                _discard_report: Dict[str, Any] = {}
                _before_tokens = estimate_tokens(_env)
                if self._poolEconomicsAllows(_env, env_budget, window_budget):
                    _env = compress_envelope(
                        _env, budget_tokens=env_budget, report=_discard_report
                    )
                    # 跨趟反馈留存：本轮实测折叠比供**下一轮**判据回读（唯一写点）。
                    # 口径与判据入参同契约（`1.0` = 压了等于没压），只是被压对象
                    # 是信封本体（池侧压缩对象即信封，非池侧是历史 —— 两者是不同
                    # 对象上的同一件事，故不并成一份读数）。
                    # 不留存则 `prior_compression_ratio` 恒为 `None` ⇒ 池侧判据
                    # 永远停在 INSUFFICIENT_DATA：开关开了也不动作，且"开了"与
                    # "关着"在读数上同形（本仓在 `success` 三态上修过的同类形态）。
                    # 尺子取自判据同一份 `estimate_tokens`，不新造第二个口径。
                    self._poolCompressionRatio = (
                        estimate_tokens(_env) / _before_tokens if _before_tokens else None
                    )
                self._poolDiscardReadout = _discard_report
            context.append(
                {"role": "user", "content": f"{_env}\n\n{user_input}" if _env else user_input}
            )

            return await self._finishContext(context)

        # 如果未启用 ContextPool，使用原有方法
        # 将所有上下文转换为 ContextInput 对象列表
        candidate_pool = []

        # 添加系统指令
        for instruction in system_instructions:
            candidate_pool.append(
                ContextInput(source=ContextSource.SYSTEM_INSTRUCTION, content=instruction)
            )

        # 添加开发者指令
        for instruction in developer_instructions:
            candidate_pool.append(
                ContextInput(source=ContextSource.DEVELOPER_INSTRUCTION, content=instruction)
            )

        # 添加用户输入
        candidate_pool.append(ContextInput(source=ContextSource.USER_INPUT, content=user_input))

        # 添加对话历史（保留 role 信息）
        for msg in conversation_context:
            candidate_pool.append(
                ContextInput(
                    source=ContextSource.CONVERSATION,
                    content=msg["content"],
                    metadata={"role": msg.get("role", "user")},
                )
            )

        # 添加记忆（W4：歧义指引挂在记忆/知识块首，与池分支同一位置）
        if retrieval_guidance:
            candidate_pool.append(
                ContextInput(source=ContextSource.MEMORY, content=retrieval_guidance)
            )
        for memory in relevant_memories or []:
            if isinstance(memory, dict):
                content = memory.get("content", str(memory))
                metadata = {k: v for k, v in memory.items() if k != "content"}
            else:
                content = str(memory)
                metadata = {}
            candidate_pool.append(
                ContextInput(source=ContextSource.MEMORY, content=content, metadata=metadata)
            )

        # 添加经验（D1 收敛：与结晶产物按内容键去重，结晶优先）
        for tag, content, prio in dedupe_experience_sources(experience_items, crystallized_patterns):
            candidate_pool.append(
                ContextInput(source=ContextSource.EXPERIENCE, content=f"{tag}{content}", priority=prio)
            )

        # 添加情感状态
        if agent_emotion:
            candidate_pool.append(
                ContextInput(
                    source=ContextSource.EMOTION,
                    content=f"用户情感: {agent_emotion.get('label', 'neutral')} (强度 {agent_emotion.get('intensity', 0.0):.2f})",
                    metadata=agent_emotion,
                )
            )

        # 添加语音上下文（与池分支同一份实现，不再重拼标签；也不再构造用不上的模块实例——
        # 那次构造会跑 EmotionModule 的导入与实例化，而实例从头到尾没被引用）
        if voice_context:
            try:
                from neurova.voice_context_module import voiceContextLines

                lines = voiceContextLines(voice_context)
                if lines:
                    candidate_pool.append(
                        ContextInput(
                            source=ContextSource.MULTIMODAL,
                            content="\n".join(lines),
                            metadata={"type": "voice_context"},
                        )
                    )
            except Exception as e:
                logger.debug("语音上下文注入跳过: %s", e)

        # 添加反思日志（非池分支：候选池自有 token 预算裁决，存全文+标题，
        # 与池归档同契约；截断只允许发生在信封渲染层）
        for log in reflection_logs:
            candidate_pool.append(
                ContextInput(
                    source=ContextSource.REFLECTION,
                    content=f"{log.get('lesson', str(log))}（{log.get('title', '')}）",
                    metadata=log,
                )
            )

        logger.debug("候选池构建完成，共 %s 个候选项", len(candidate_pool))

        # Phase 3.5: 从候选池构建上下文
        if not hasattr(self._agent, "context_builder") or self._agent.context_builder is None:
            logger.warning("context_builder 不可用，降级为简单上下文构建（保留已收集的候选上下文，避免丢失记忆/对话）")
            # Bug T-1 修复:降级路径也注入当前时间(避免 LLM 误用训练截止日期)
            # 根因修复（P2-#16）: 降级路径原先直接丢弃已构建的 candidate_pool，
            # 导致记忆/对话上下文全部丢失。此处保留候选上下文，仅丢失优先级压缩。
            fallback = [{"role": "system", "content": "\n\n".join(system_instructions)}]
            # 审计⑬：SYSTEM_INSTRUCTION 已并入上面的 system 消息、USER_INPUT
            # 由末条信封消息承载——候选池里这两类原样重发会造成双份
            for item in candidate_pool:
                if getattr(item, "source", None) in (
                    ContextSource.SYSTEM_INSTRUCTION,
                    ContextSource.USER_INPUT,
                ):
                    continue
                content = getattr(item, "content", None)
                if content:
                    fallback.append({"role": "user", "content": str(content)})
            # 批次 A：降级路径与主路径同构——候选内容以瞬态信封挂末条 user
            # 消息（免疫句/缓存语义一致），不再散落为多条裸 user 消息
            from neurova.context.envelope import (
                build_envelope as _build_envelope,
                build_time_block as _build_time_block,
            )

            _memory_lines = [
                str(item.content)
                for item in candidate_pool
                if getattr(item, "content", None) and "MEMORY" in str(getattr(item, "source", ""))
            ]
            _env = _build_envelope(
                {"memories": "\n".join(_memory_lines), "time": _build_time_block()}
                if _memory_lines
                else {"time": _build_time_block()}
            )
            fallback.append({"role": "user", "content": f"{_env}\n\n{user_input}" if _env else user_input})
            return await self._finishContext(fallback)

        context = self.context_builder.build_from_pool(
            candidate_pool,
            token_budget=TokenBudget(max_total=16000),
            conversation_history=None,
            user_input=user_input,
        )

        # Phase 4: 压缩上下文（如果需要）
        context = self.context_builder.compress_if_needed(context)

        # 审计⑦：发模型前最后一刻修复 tool 配对（injector 路径同样可能
        # 收到被剥离 tool_calls 的会话历史）
        try:
            from neurova.context.recovery import repair_tool_turns

            context = repair_tool_turns(context)
        except Exception as e:  # noqa: BLE001 - 修复故障不阻断上下文构建
            logger.debug("tool-turn 修复跳过: %s", e)

        return await self._finishContext(context)

    async def _finishContext(self, context: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """装配出口的唯一收尾点（D5 / B6-11）：反思记账 + 降档兜底。

        **为什么收在出口而不是各装配分支里**：三条分支（池 / 非池降级 / 非池
        经 builder）各自 `return`，账目必须按**真发出去的视图**判——按分支各写
        一份判定就是三份判据，改一处漏两处（修复教义第 6 条）。且分支内部
        `draw` 之后还有一步 `compress_envelope` 确定性淘汰，只有出口能看见
        最终落地形态。
        """
        try:
            await self._accountReflectionInjection(context)
        except Exception as exc:  # noqa: BLE001 - 记账故障不阻断上下文构建
            readout = self._contextHealthSlot("reflection_injection")
            readout["last_error"] = f"{type(exc).__name__}: {exc}"
            logger.warning("反思进视图记账失败（已在读数点名）: %s", exc)
        # P1-6：注入 write-ahead——装配出口先落账、后进模型。三条分支的最终
        # 视图都从这里出去（本方法是唯一出口），取最后一条 user 消息（信封 +
        # 本轮输入）字节级留痕：崩在「模型已见、回复未落盘」之间时，账本是
        # 知道模型当时看到了什么的唯一事实源。会话身份缺席（非聊天路径）不记
        # ——没有会话就没有可挂的账本。落账失败不阻断（读数与日志点名）。
        try:
            from neurova.core.turn_context import get_turn_session_id
            from neurova.context.injection_ledger import recordInjection

            _waSession = get_turn_session_id()
            if _waSession:
                _lastUser = next(
                    (m for m in reversed(context)
                     if isinstance(m, dict) and m.get("role") == "user"),
                    None,
                )
                if _lastUser is not None:
                    recordInjection(
                        _waSession,
                        kind="final_user_view",
                        content=str(_lastUser.get("content") or ""),
                        meta={"messages_in_view": len(context)},
                    )
        except Exception as exc:  # noqa: BLE001 - 账本故障不阻断上下文构建
            logger.warning("注入 write-ahead 落账失败（不阻断）: %s", exc)
        return context

    async def _accountReflectionInjection(self, context: List[Dict[str, Any]]) -> None:
        """进视图才记账 + 未进视图降档兜底（D5 两条，单点实现）。

        - **记账**：`applied` 与本轮痕迹（`core.turn_context` 的
          `injected_reflections`，效力裁决的输入）只给真的出现在视图注入面里的
          条目 —— 判据是 `context/reflection_view.enteredViewIds`（客观文本比对，
          按 `parse_envelope` 解析信封块），不是"draw 取出了它"，也不是"选中了它"。
        - **降档**：连续 `VIEW_MISS_LIMIT` 轮被选中却从未进视图的条目走**既有**
          降档单一事实源 `GrowthLogManager.register_negative_feedback`（只降不删，
          跌破阈值转 rejected）。不新建降档实现：第二份置信度账必然漂移。
        """
        from neurova.context.reflection_view import VIEW_MISS_LIMIT, enteredViewIds

        candidates = list(getattr(self, "_turnReflectionCandidates", None) or [])
        self._turnReflectionCandidates = []
        authored = list(getattr(self, "_turnAuthoredTexts", None) or [])
        self._turnAuthoredTexts = []
        readout = self._contextHealthSlot("reflection_injection")
        readout["selected"] = len(candidates)
        readout["missed"] = 0
        readout["entered_view"] = 0
        readout["last_error"] = None
        if not candidates:
            return

        lessons = [(entry.id, self._reflectionLesson(entry)) for entry in candidates]
        entered = enteredViewIds(context, lessons, authored)
        enteredCandidates = [entry for entry in candidates if entry.id in entered]
        missedCandidates = [entry for entry in candidates if entry.id not in entered]

        readout["entered_view"] = len(enteredCandidates)
        readout["missed"] = len(missedCandidates)

        # 复用既有的"标记并挂痕迹"单源（`mark_injected_logs`）——它只负责已被
        # 确认进视图的那批，判定在 `enteredViewIds` 一处。**空集也要写**：痕迹的
        # 语义是"本轮真进视图的反思 id"，不写就沿用上一轮的值，效力裁决会拿旧痕迹
        # 去裁决一个从没注入过教训的轮次（实测：本轮 history 块被压缩整块淘汰后，
        # 痕迹仍留着上一轮的 id）。
        await mark_injected_logs(self.growth_log_manager, enteredCandidates)
        # 降档：连击按条目累计，进视图即清零
        streaks = self._reflectionMissStreaks()
        for entry in enteredCandidates:
            streaks.pop(entry.id, None)
        for entry in missedCandidates:
            streak = streaks.get(entry.id, 0) + 1
            if streak >= VIEW_MISS_LIMIT:
                streaks[entry.id] = 0
                if self.growth_log_manager is not None:
                    self.growth_log_manager.register_negative_feedback(entry.id)
                    readout["demoted"] += 1
            else:
                streaks[entry.id] = streak

    def _reflectionMissStreaks(self) -> dict:
        """逐条目的「连续未进视图」计数表（实例级惰性补建，见类级声明处）。"""
        streaks = getattr(self, "_reflectionMissStreak", None)
        if not isinstance(streaks, dict):
            streaks = self._reflectionMissStreak = {}
        return streaks

    @staticmethod
    def _reflectionLesson(entry: Any) -> str:
        """条目的教训正文（渲染侧同一个取法：`insights[0]` 优先，回落 content/title）。"""
        insights = getattr(entry, "insights", None) or []
        return str((insights[0] if insights else getattr(entry, "content", "")) or getattr(entry, "title", ""))

    @staticmethod
    def _windowChunkIdentity(message: Dict[str, Any]) -> tuple:
        """窗口消息 →（归档来源域, 内容）的**唯一**派生处。

        归档侧按来源分域：`role=tool` 走 `TOOL_CALL`，其余走 `CONVERSATION`。
        折叠侧的指纹与防召回集合必须复用同一份派生——各自写一份"一律
        CONVERSATION"会让工具结果这一支永远匹配不到池内条目（B6-10 批次 B：
        零丢失判据报假缺失，而防召回对工具归档恒不命中，折叠白做）。
        """
        from neurova.context_pool import ContextSource

        msg = message or {}
        if msg.get("role") == "tool":
            return ContextSource.TOOL_CALL, msg.get("content", "")
        return ContextSource.CONVERSATION, msg.get("content", "")

    def _windowChunkHash(self, message: Dict[str, Any]) -> str:
        """窗口消息的归档指纹（与归档侧同源，见 `_windowChunkIdentity`）。"""
        from neurova.context_pool import ContextInput

        source, content = self._windowChunkIdentity(message)
        return ContextInput.compute_hash(source, content)

    def _archive_conversation_to_pool(self, conversation_context: List[Dict[str, Any]]) -> None:
        """P1-1① 写入侧归档：对话轮次打标 + tool 结果以 TOOL_CALL 源入池。

        - user 消息开新轮（assign_turn_ids → turn_N）
        - role=tool 的消息以 TOOL_CALL 源归档并写 pairs_with=当前轮——
          配对完整性校验（pool.draw 出口 validate_pairing）的锚点；
          视图选取产生的孤儿会在出口被剔除，池内归档不受影响
        """
        # 局部导入（与 build_context 同模式，避免模块级循环依赖）
        from neurova.context_pool import ContextInput, ContextSource

        archived_hashes: set = set()
        # QwenPaw 对照批 C4：tool_call_id → 工具名反查表（recall 防自污染的打标依据）
        tool_name_by_call_id: Dict[str, str] = {}
        for msg, _tid in assign_turn_ids(conversation_context):
            for call in (msg or {}).get("tool_calls") or []:
                call_id = (call or {}).get("id")
                call_name = ((call or {}).get("function") or {}).get("name") or ""
                if call_id and call_name:
                    tool_name_by_call_id[str(call_id)] = str(call_name)
        for msg, turn_id in assign_turn_ids(conversation_context):
            role = (msg or {}).get("role", "user")
            source, content = self._windowChunkIdentity(msg)
            archived_hashes.add(ContextInput.compute_hash(source, content))
            if source == ContextSource.TOOL_CALL:
                tool_call_id = msg.get("tool_call_id")
                metadata = {
                    "role": "tool",
                    "turn_id": turn_id,
                    "pairs_with": turn_id,
                    "tool_call_id": tool_call_id,
                    # C4：工具名随条目落池——recall 族工具的结果在召回读侧被排除
                    # （防"上次 recall 的结果"污染本次检索）。
                    "tool_name": tool_name_by_call_id.get(str(tool_call_id))
                    or msg.get("name") or "",
                }
            else:
                metadata = {"role": role, "turn_id": turn_id}
            self.context_pool.add_context(
                ContextInput(source=source, content=content, metadata=metadata)
            )
        # 修2：暴露本轮归档的窗口 hash 集（窗口折叠发生在归档之后——零丢失判据）
        self._last_archived_window_hashes = archived_hashes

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








    @staticmethod
    def _buildRecentTurnsAnchor(window_msgs) -> str:
        """B10 解法（双通道之近轮通道）：近轮要点锚。

        从最近 3 条视图消息提取要点（各截 160 字符）。短输入（"继续"）的
        任务语境经此进入近轮通道——高门槛（0.75）、小预算（召回额度×30%）、
        带 [近轮相关] 标注，不再混入输入通道（单复合锚的泄漏根因）。
        """
        tail = [
            str((m or {}).get("content") or "").strip()
            for m in (window_msgs or [])[-3:]
            if str((m or {}).get("content") or "").strip()
        ]
        recent = " ".join(item[:160] for item in tail)
        return f"近轮要点：{recent}" if recent else ""

    @staticmethod
    def _dualChannelEnabled() -> bool:
        """双通道召回开关（B10 解法）：默认开（2026-11-15 转正——探针复测
        输入通道泄漏归零、近轮通道受控命中）；NEUROVA_RECALL_DUAL_CHANNEL=0
        关闭（kill-switch，回到单通道纯输入锚）。"""
        import os as _os

        return _os.environ.get("NEUROVA_RECALL_DUAL_CHANNEL", "1") != "0"

    @staticmethod
    def _historyRowBody(ctx) -> str:
        """池召回行正文（按来源打标）：输入通道加 [历史回忆] 前缀，近轮通道加 [近轮相关] 前缀。"""
        from neurova.context_pool import ContextSource

        if ctx.source == ContextSource.CONVERSATION:
            role_label = "助手" if (ctx.metadata or {}).get("role") == "assistant" else "用户"
            return f"{role_label}: {ctx.content}"
        if ctx.source == ContextSource.MEMORY:
            return f"[记忆] {ctx.content}"
        if ctx.source == ContextSource.EXPERIENCE:
            return f"[经验] {ctx.content}"
        if ctx.source == ContextSource.REFLECTION:
            return f"[反思] {ctx.content}"
        return str(ctx.content)



    # ══════════════════════════════════════════════════════════════
    # 系统提示构建
    # ══════════════════════════════════════════════════════════════

    def mark_last_view_seen(self) -> int:
        """P1-1④ ack 集：确认最近一次视图内的池 chunk 已被模型成功读过。

        由 chat_pipeline 在 LLM 请求成功后调用；pool 侧据此做分层剪枝
        （未读 TOOL_CALL 优先入视图，已读的作为折叠候选）。
        """
        try:
            pool = getattr(self, "context_pool", None)
            if pool is None or not self._last_view_hashes:
                return 0
            return pool.mark_hashes_seen(self._last_view_hashes)
        except Exception:
            logger.debug("视图已读确认失败（忽略）", exc_info=True)
            return 0

    def get_ledger_db(self):
        """P1-1③：暴露驱逐台账持久层（GC 定时任务/诊断用）；未启用返回 None。"""
        pool = getattr(self, "context_pool", None)
        return getattr(pool, "_ledger_db", None) if pool else None

    def _workspace_docs_section(self) -> str:
        """P0-1：工作区 AGENTS.md 文档树段（根→子目录层级拼接
        + 字节预算截断）；无文档返回空串（调用方零注入，system prompt 零变化）。

        单源约束：build_context（chat_pipeline 实际调用路径）与
        build_system_prompt（工具方法）都必须经由此 helper——时间段/规则段
        曾因双路径各自拼装漂移过，本段从一开始就收敛单源。
        """
        try:
            from neurova.context.workspace_docs import collect_workspace_docs

            docs = collect_workspace_docs(
                str(getattr(self.config, "workspace_path", "") or "")
            )
            if docs:
                return "## 工作区文档（AGENTS.md）\n" + docs
        except Exception:  # noqa: BLE001 - 文档收集失败不阻断 system prompt
            logger.warning("工作区文档收集失败(跳过)", exc_info=True)
        return ""

    def _resolve_recall_flag(self, config_attr: str, settings_key: str) -> bool:
        """技能召回开关三态解析（2026-09-15 SettingPage 收口）。

        agent 显式配置（AgentConfig 非 None）> app_settings advanced 段
        （SettingPage 高级选项卡，默认开）> 存储故障回退 True。
        """
        explicit = getattr(self.config, config_attr, None)
        if explicit is not None:
            return bool(explicit)
        try:
            from neurova.core.app_settings import get_advanced_settings

            return bool(get_advanced_settings().get(settings_key, True))
        except Exception:  # noqa: BLE001 - 设置故障不关闭功能（inline 路径等价可用）
            return True

    def _skill_catalog_section(self) -> str:
        """P0-3 可用技能目录段。

        单源 helper：build_context（实际调用路径）与 build_system_prompt 共用，
        与 _workspace_docs_section 同纪律（防双路径漂移）。目录按**稳定模式**
        渲染（不随轮次输入过滤 paths 技能）——尊重 build_context "system 会话
        内字节稳定"设计；paths 条件激活在工具面 _build_tools_for_llm 按真实
        输入执行。无注册表/无启用技能返回空串（零注入，system prompt 零变化）。

        Wave E：turn skills_off（P2-4 cold 臂）整体压制；provisional 技能软标注
        """
        try:
            from neurova.core.turn_context import get_turn_skills_off

            if get_turn_skills_off():
                return ""
        except Exception:  # noqa: BLE001
            pass
        if not self._resolve_recall_flag("skill_catalog_enabled", "skill_catalog_enabled") or (
            self.skill_registry is None
        ):
            return ""
        try:
            from neurova.skills.skill_injection import render_skill_catalog

            def _onPresent(name: str, view=None) -> None:
                """目录渲染回调：只记呈现账，故障不得改变目录输出。

                账本归轮次技能漏斗单源（turn_context），此处只是写入方之一；
                呈现与派发的归因在 post-chat flush（compute_skill_funnel_update）。
                """
                try:
                    from neurova.core.turn_context import recordTurnSkillPresentation

                    pool, owner = ("agent", "")
                    if view is not None:
                        pool, owner = view.provenance_for(name)
                    recordTurnSkillPresentation(name, pool=pool, owner_key=owner)
                except Exception:  # noqa: BLE001 - 记账故障不影响 prompt 装配
                    pass

            budget = int(getattr(self.config, "skill_catalog_budget_chars", 8000) or 8000)

            # Wave H-W2：轮级可见视图在场 → 目录源 = 三库合并视图（trust 软
            # 标注同视图）；视图缺席回退现状 agent registry + agent 库账本。
            _view = None
            try:
                from neurova.core.turn_context import get_turn_skill_view

                _view = get_turn_skill_view()
            except Exception:  # noqa: BLE001
                _view = None
            if _view is not None:
                catalog = render_skill_catalog(
                    _view.registry_view(), max_chars=budget, trust_lookup=_view.trust_for,
                    on_present=lambda n: _onPresent(n, _view),
                )
                if catalog:
                    return SKILL_CATALOG_HEADER + "\n" + catalog + "\n" + SKILL_CATALOG_HINT
                return ""

            _trust = None
            try:
                from neurova.skills.library_service import agentLibrary

                _tmap = {}
                for _sid, _info in agentLibrary(
                    str(getattr(self.config, "agent_id", "") or "default")
                ).iter_skills():
                    _st = ((_info.get("identity") or {}).get("trust") or {}).get("state")
                    if _st:
                        _tmap[_sid] = _st
                if _tmap:
                    _trust = _tmap.get
            except Exception:  # noqa: BLE001 - 信任读数不可用不影响目录
                _trust = None

            catalog = render_skill_catalog(
                self.skill_registry, max_chars=budget, trust_lookup=_trust,
                on_present=_onPresent,
            )
            if catalog:
                return SKILL_CATALOG_HEADER + "\n" + catalog + "\n" + SKILL_CATALOG_HINT
        except Exception:  # noqa: BLE001 - 目录渲染失败不阻断 system prompt
            logger.warning("技能目录渲染失败(跳过)", exc_info=True)
        return ""

    def build_system_prompt(self, tools_desc: str = "") -> str:
        """构建系统提示（Phase 6.5: 统一行为规则配置）。

        使用配置的行为规则，确保 build_system_prompt() 和 chat() 中的
        developer_instructions 保持一致。

        Bug T-1 修复:在 prompt 末尾注入当前时间上下文,避免 LLM 误用训练截止日期。
        批次 C：与 build_context 主链同步追加恒定规则段（双路径一致）。
        """
        parts = [self.soul]

        if self.personality:
            parts.append("\n\n## 性格特征\n" + self.personality)

        # 添加宪法/行为准则
        if self.config.constitution:
            parts.append("\n\n## 行为准则（宪法）\n" + self.config.constitution)

        from neurova.context.rules_sections import BEHAVIOR_RULES_HEADER, build_all_sections

        parts.append(
            "\n\n"
            + build_all_sections(workspace_path=str(getattr(self.config, "workspace_path", "") or ""))
        )

        # P0-1：工作区 AGENTS.md 文档树——单源 helper，
        # 与 build_context 主链共用（防双路径漂移）
        workspace_section = self._workspace_docs_section()
        if workspace_section:
            parts.append("\n\n" + workspace_section)

        # P0-3：可用技能目录段——同单源 helper
        catalog_section = self._skill_catalog_section()
        if catalog_section:
            parts.append("\n\n" + catalog_section)

        # 使用配置的行为规则
        if self.config.behavior_rules:
            parts.append("\n\n" + BEHAVIOR_RULES_HEADER + "\n")
            parts.extend(self.config.behavior_rules)

        if tools_desc:
            parts.append("\n\n## 可用工具\n" + tools_desc)

        # Bug T-1 修复:注入当前时间上下文(避免 LLM 误用训练截止日期回答时间问题)
        # 动态读取系统时间,每次调用 build_system_prompt 都反映当前时刻。
        parts.append(self._build_current_time_section())

        return "\n".join(parts)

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

    def _get_local_timezone_name(self) -> str:
        """获取本地时区 IANA 名称(供 _build_current_time_section 使用)。

        优先级:
        1. 环境变量 TZ(用户显式设置)
        2. Windows 注册表 / /etc/localtime 软链(系统默认)
        3. 回退到 Asia/Shanghai(中国用户默认)
        """
        import os

        # 1. 环境变量
        env_tz = os.environ.get("TZ")
        if env_tz:
            return env_tz

        # 2. 尝试从系统获取
        try:
            import time as _time
            # time.tzname 返回 (标准时区名, 夏令时时区名),如 ('中国标准时间', '中国夏令时')
            # 这些不是 IANA 名称,但我们可以映射常见情况
            tzname = _time.tzname[0] if _time.tzname else ""
            if "China" in tzname or "中国" in tzname or "PRC" in tzname:
                return "Asia/Shanghai"
            if "Tokyo" in tzname or "Japan" in tzname or "日本" in tzname:
                return "Asia/Tokyo"
            if "Seoul" in tzname or "Korea" in tzname or "韩国" in tzname:
                return "Asia/Seoul"
            # 其他情况:用 UTC 偏移推断
            offset_sec = -_time.timezone if not _time.daylight else -_time.altzone
            offset_hours = offset_sec / 3600
            if offset_hours == 8:
                return "Asia/Shanghai"
            if offset_hours == 9:
                return "Asia/Tokyo"
            if offset_hours == 0:
                return "UTC"
            if offset_hours == -5:
                return "America/New_York"
            if offset_hours == -8:
                return "America/Los_Angeles"
        except Exception:
            pass

        # 3. 回退到中国默认时区(本项目主要用户群体)
        return "Asia/Shanghai"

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


def dedupe_experience_sources(experiences, crystallized_patterns):
    """D1 经验注入收敛：普通经验与结晶产物按内容键去重（结晶优先保留）。

    此前两条注入管线（EKB 经验 / PatternCrystallizer 产物）互不感知，
    同一条经验会以 70/80 两个优先级重复进池。key = 内容去空白前 100 字符。

    工单 007：普通经验的优先级改由 006 的采纳后证据决定，不再无条件 70——
    "上次照这条做砸了"与"上次照这条做成了"不得在 prompt 里同权争位。
    证据缺席（NULL / 其他生产者给的裸条目）回落基线 70：没测到既不是加分项
    也不是扣分项（D1）。结晶产物的 80 基准不动，其生命周期归 017。

    工单 015：人工降权接进同一张表，压在全部证据档之下（`demoted 45`）。
    `endorsed` **不占档**——人说过"可以用"不等于这条被执行成功过，让它冒领 78
    就是把判断洗成证据；`suppressed` 也不在这里处理，隐藏已在检索侧出局。
    Returns: List[(tag, content, priority)]
    """
    import re as _re

    _ADOPTION_PRIORITY = {
        "success": 78,
        "unevidenced": 65,
        "failure": 55,
    }
    _EXPERIENCE_BASELINE = 70
    _DEMOTED_PRIORITY = 45

    def _key(c: str) -> str:
        return _re.sub(r"[\s]+", "", str(c))[:100]

    def _prio(item) -> int:
        if isinstance(item, dict) and item.get("operator_disposition") == "demoted":
            return _DEMOTED_PRIORITY
        outcome = item.get("adoption_outcome") if isinstance(item, dict) else None
        return _ADOPTION_PRIORITY.get(outcome, _EXPERIENCE_BASELINE)

    seen = set()
    out = []
    # 结晶产物先入（同内容时按优先级保留结晶副本）
    pairs = [(("[结晶经验] ", p, 80)) for p in (crystallized_patterns or [])] + [
        (("", e, _prio(e))) for e in (experiences or [])
    ]
    for tag, item, prio in pairs:
        content = item.get("content", str(item)) if isinstance(item, dict) else str(item)
        k = _key(content)
        if k in seen:
            continue
        seen.add(k)
        out.append((tag, content, prio))
    return out
