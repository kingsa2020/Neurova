# -*- coding: utf-8 -*-
"""ContextOrchestrator 健康读数、运行装配与生命周期。"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Dict, Optional

from neurova.context.builder import ContextBuilder
from neurova.context.injector import UnifiedContextInjector
from neurova.context.models import TokenBudget
from neurova.context.orchestrator_fold import _foldRecallWindowTurnsForShape
from neurova.core.logger import get_logger

logger = get_logger(__name__)

# A12-01：本轮有效会话身份的任务级覆盖（并发 build_context 各自隔离；不是
# 共享可变属性）。未设置时回落到原有回落链。
_TURN_SESSION_UNSET = object()
_TURN_SESSION_OVERRIDE: ContextVar = ContextVar(
    "neurova_context_orchestrator_turn_session", default=_TURN_SESSION_UNSET
)


def _resolveTurnSessionForBuild(orch: Any, chat_room_id: str) -> Optional[str]:
    """按本轮调用参数解析会话键：房间 → 构造期显式覆盖 → 每轮身份单源。"""
    room = str(chat_room_id or "").strip()
    if room:
        return room
    explicit = getattr(orch, "_session_id", None)
    if explicit:
        return str(explicit)
    agent = getattr(orch, "_agent", None)
    turn_session = getattr(agent, "current_session_id", None) if agent is not None else None
    if not isinstance(turn_session, str):
        turn_session = ""
    return turn_session.strip() or None


class ContextRuntimeMixin:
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
            # HS-29：召回/注入读面通用失效与反撤回标记计数（单源字段同 freshness.emptyRetractionTrace）。
            "retraction_markers": {
                "checked": 0,
                "hits": 0,
                "retracted": 0,
                "invalid": 0,
                "stale": 0,
                "contested": 0,
                "dropped": 0,
                "enabled": True,
                "action": "mark",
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
        override = _TURN_SESSION_OVERRIDE.get()
        if override is not _TURN_SESSION_UNSET:
            return str(override or "").strip() or None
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
                model_name=str(getattr(self._agent.config, "llm_model", "") or ""),
                provider_id=str(getattr(self._agent.config, "llm_provider", "") or ""),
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
