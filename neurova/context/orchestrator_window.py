# -*- coding: utf-8 -*-
"""ContextOrchestrator 窗口预算、抑制与折叠水位。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.context.recovery import assign_turn_ids
from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ContextWindowMixin:
    async def _apply_window_budget(
        self,
        conversation_context: list,
        budget_tokens: int,
        cache_key: Optional[str] = None,
        turn_scope: Optional[str] = None,
        state: Optional[dict] = None,
    ) -> list:
        """窗口预算裁剪：未超预算原样返回；超预算折叠老消息为摘要行 + 尾部窗口。

        - 跨轮增量：已摘要覆盖的消息 hash 记入 _window_compaction_cache，
          后续折叠只对新落入折叠区的消息做增量摘要（previous_summary 传递）。
        - 归档先行：本方法在 _archive_conversation_to_pool 之后调用，
          折叠只影响视图，原文零丢失。
 - P0-2：auto_compact_enabled=False 时原样返回；
          有效预算 = min(budget, 模型上下文窗口×90%) 硬顶。
        """
        from neurova.context.window_compactor import (
            compact_window,
            estimate_window_tokens,
            normalizeViewMessages,
        )

        if state is not None:
            state.setdefault("folded_hashes", set())
        # 计量带模型名（B 卡合流）：现场有模型名即传，溢出保证金按模型生效
        # （无记录=1.0，估算与既有行为一致）。
        modelName = str(getattr(self.config, "llm_model", "") or "")

        # P0-2：显式关闭语义——超预算也原样返回（调用方自行承担窗口超限）
        if not getattr(self, "auto_compact_enabled", True):
            return normalizeViewMessages(conversation_context)

        # P0-2：硬顶钳制——配置预算再大也不越过模型上下文的 90%
        # （判据单源 `_effectiveWindowBudget`，调用方已按同一值给出入参；此处
        # 保留一次钳制以便 `_apply_window_budget` 被直接调用时行为不变）
        budget_tokens = self._effectiveWindowBudget(budget_tokens)

        msgs = normalizeViewMessages(conversation_context)
        if not msgs:
            return []

        session_key = cache_key or self._resolve_window_cache_key()
        cache = self._window_cache_slot(session_key)
        if turn_scope is not None:
            # A12-01：作用域随会话槽保存（并发会话各写各的槽，不碰池共享属性）
            cache["_turn_scope"] = turn_scope
        total_tokens = estimate_window_tokens(msgs, model_id=modelName)

        # ── SC-7：反思游标水印刷新（MetaLedger 只读；每轮建图一次 SELECT）。
        self._refreshReflectionWatermark(cache, len(msgs))

        # ── B5：触发判据（预算击穿 ∨ 增长门），单源 fold_trigger.decideFoldTrigger。
        # 门默认开（2026-11-15 跑数据转正；NEUROVA_FOLD_GROWTH_GATE=0 关闭）：
        # 关闭时只有击穿才折，
        # 与改前行为一致。
        from neurova.context.fold_trigger import (
            REASON_CACHE_DEFERRED,
            REASON_FIXED_INTERVAL,
            REASON_GROWTH_GATE,
            REASON_STUCK_SUPPRESSED,
            assessFoldTrigger,
            splitFrozenCoveredPrefix,
            suppressProactiveFold,
        )

        # 计量带模型名（B 卡合流）：溢出保证金按模型生效（无记录=1.0，行为不变）。
        # SC-3：判定经 assessFoldTrigger 取得（内部即 decideFoldTrigger 单源，
        # foldable 推导收口到判据层，本层不再另写 len-6 一份）。
        # P1-6：池里已有摘要覆盖（covered/summary/增量基线任一在场）时如实传入，
        # 增长门占用下限按迟滞抬升——刚折过的窗口不因小幅增长立刻再折。
        hasSummaryCover = (
            bool(cache.get("covered"))
            or bool(cache.get("summary"))
            or int(cache.get("last_fold_tokens") or 0) > 0
        )
        decision = assessFoldTrigger(
            total_tokens=total_tokens,
            budget_tokens=budget_tokens,
            last_fold_tokens=int(cache.get("last_fold_tokens") or 0),
            last_fold_msgs=int(cache.get("last_fold_msgs") or 0),
            total_msgs=len(msgs),
            has_existing_summary=hasSummaryCover,
        ).decision

        # ── SC-2：卡住抑制（接现成元认知读数，不新造卡住检测器）——命中时
        # 该轮不主动折叠。只作用于增长门主动路径；预算击穿（被动兜底）不受理
        # （对照文档 §9.5 第 1 条：容量优先，顺序不可倒置）。
        if decision.should_fold and decision.reason == REASON_GROWTH_GATE:
            stuckSignal = self._stuckSuppressionSignal()
            if stuckSignal.get("hit"):
                self._recordFoldSuppression("stuck", stuckSignal)
                decision = suppressProactiveFold(decision, REASON_STUCK_SUPPRESSED)

        # ── P0-1：缓存盈亏平衡闸（只管辖增长门主动折叠；预算击穿与固定间隔
        # 不受管辖——安全线优先，与卡住抑制同序）。命中 defer 改判不折，
        # 归因 cache_deferred：读数面看到"门想折、被缓存经济学按住"。
        if decision.should_fold and decision.reason == REASON_GROWTH_GATE:
            cacheGate = self._cacheBreakEvenSignal(decision, cache, modelName)
            if cacheGate.get("defer"):
                self._recordFoldSuppression("cache", cacheGate)
                decision = suppressProactiveFold(decision, REASON_CACHE_DEFERRED)

        self._recordFoldTriggerReadout(decision)
        if not decision.should_fold:
            # B2：零折叠轮也走冻结头——视图 = 冻结摘要行 + 未覆盖尾部，
            # 已覆盖前缀不再以裸原文反复进出视图（前缀缓存跨轮存活）。
            return self._frozenView(msgs, cache, session_key=session_key)

        # ── B2：冻结已折叠前缀，折叠只作用于未覆盖尾部（增量折叠）。
        # 改前每次折叠都对整窗重切重摘（previous_summary 链式续写），视图头部
        # 摘要行逐轮改写 → KV 前缀缓存每轮失效。冻结分区后：头部按既有代际
        # 渲染并缓存在折叠槽（两次折叠之间逐字节复用），新摘要只覆盖尾部增量。
        frozen, rest = splitFrozenCoveredPrefix(
            msgs, cache.get("covered") or set(), self._windowChunkHash
        )
        incremental = bool(frozen) and bool(rest)
        if incremental:
            head_rows = cache.get("frozen_head_rows")
            if not head_rows:
                head_rows = self._renderFrozenHead(cache, budget_tokens, session_key=session_key)
            head_tokens = estimate_window_tokens(head_rows, model_id=modelName)
            fold_budget = max(1000, budget_tokens - head_tokens)
            if (
                decision.reason != REASON_FIXED_INTERVAL
                and estimate_window_tokens(rest, model_id=modelName) <= fold_budget
            ):
                # 尾部未超份额：本轮零折叠（无摘要调用，头部字节稳定）。
                # SC-4 固定间隔臂例外：间隔到期即折是其政策本体，不受
                # "视图尚在预算内"的省摘要优化豁免（该优化服务于增长门）。
                cache["frozen_head_rows"] = head_rows
                logger.info(
                    "[WINDOW_COMPACT] 增量尾部未超份额，零折叠（reason=%s, 尾部 %d 条/%d token，份额 %d）",
                    decision.reason, len(rest), estimate_window_tokens(rest, model_id=modelName), fold_budget,
                )
                return head_rows + rest
            fold_source: list = rest
            previous_summary = ""  # 增量折叠不续写冻结摘要——旧代保持字节稳定
            if decision.reason == REASON_FIXED_INTERVAL:
                # SC-4 固定间隔臂：与增长门主动折叠同款——把折叠目标压到
                # 未覆盖尾部的一半，compact_window 才会真的动作（尾部未超
                # 预算时其"超预算才折"不会动作）。
                fold_budget = max(1000, int(estimate_window_tokens(rest) * 0.5))
        else:
            fold_source = msgs
            previous_summary = str(cache.get("summary") or "")
            fold_budget = budget_tokens
            if decision.reason in (REASON_GROWTH_GATE, REASON_FIXED_INTERVAL):
                # B5 增长门主动折叠：源窗口未超预算，compact_window 的"超预算才折"
                # 不会动作——把折叠目标压到当前占用的推荐比例（对齐
                # split_window_by_budget 的 target_ratio=0.5），即"收走已消费的
                # 老一半增量，保留近期区"。SC-4 固定间隔臂同款（主动折叠族）。
                fold_budget = max(1000, int(total_tokens * 0.5))

        # ── SC-1/SC-8：软保护切分（相位边界锚点 + 活跃教训引用原文）——
        # 折叠只取保护边界之前的区间，锚点/被引用原文整段保留在视图，其余
        # 照常入池。只作用于增长门主动路径；击穿路径容量优先，不做机械豁免
        # （KEEP 面教义仍会指导摘要器保留教训证据——"降档"路径）。
        carry_msgs: List[dict] = []
        if decision.reason == REASON_GROWTH_GATE:
            phaseSignal = self._phaseSuppressionSignal(
                session_key
            )
            if phaseSignal.get("active"):
                self._recordFoldSuppression("phase", phaseSignal)
            fold_source, carry_msgs = self._softProtectFoldSource(
                fold_source,
                phaseActive=bool(phaseSignal.get("active")),
                lessons=self._activeLessonMetas(),
            )
            if carry_msgs:
                self._contextHealthSlot("fold_suppression")["lesson_protected_last"] = len(
                    carry_msgs
                )
            if not fold_source:
                # 保护边界吞掉了全部可折区：本轮零折叠（软抑制，不硬造折叠）
                self._recordFoldSuppression(
                    "protected_all", {"carried": len(carry_msgs)}
                )
                return self._frozenView(msgs, cache, session_key=session_key)

        # 增量防抖（两条路径同判据）：距上次成功摘要新追加的消息数 ≤ 阈值时
        # 复用缓存摘要/免调摘要（省一轮摘要 LLM——实测摘要链路 30s+）。
        # 增量路径的零折叠判据在上面份额检查里；这里防的是"尾部略超份额"
        # 的小增量轮——照旧折叠但**不调摘要**（静态桩、覆盖账不推进，
        # P1-2 的不记假账纪律不变），增量累积过阈值后再真摘要。
        last_count = cache.get("last_count", 0)
        delta_msgs = (len(msgs) - last_count) if last_count else len(msgs)
        reuse_summary = bool(cache.get("summary")) and delta_msgs <= self._DELTA_RESUMMARY_MSGS
        summarize = None if reuse_summary else self._build_window_summarizer()

        # A4（对照改进项）：按缓存画像自适应折叠目标（无有效前缀缓存的模型
        # 折得更深——视图大小直接进账单；缓存生效模型浅折保前缀）。
        fold_target_ratio, cacheProfile = self._cacheAdaptiveFoldTarget()
        cacheFace = self._contextHealthSlot("cache_adaptive")
        cacheFace.update({
            "model": cacheProfile.get("model"),
            "calls": cacheProfile.get("calls"),
            "hit_rate": cacheProfile.get("hit_rate"),
            "sufficient": cacheProfile.get("sufficient"),
            "fold_target_ratio": fold_target_ratio,
        })

        # ── SC-7：反思节律对齐（候选排序信号，非触发门）——已编译事件对应的
        # 更早消息提前进入本轮折叠候选：保留区压到反思边界之后。触发判定
        # （decideFoldTrigger）、keep_min 尾保护与池归档均不受影响。
        fold_budget = self._capFoldBudgetByReflection(
            fold_budget,
            fold_source,
            startOffset=len(frozen) if incremental else 0,
            cache=cache,
            targetRatio=fold_target_ratio,
        )

        compaction = await compact_window(
            fold_source,
            fold_budget,
            summarize=summarize,
            previous_summary=previous_summary,
            target_ratio=fold_target_ratio,
            # T-11e（工单 §12.7 判据 6）：关键路径**只付一次**摘要 LLM 调用。
            summary_max_retries=0,
            summary_call_budget=1,
        )
        if compaction is None or compaction.compacted_count == 0:
            self._last_folded_hashes = set()
            if state is not None:
                state["folded_hashes"] = set()
            return msgs

        # 本轮被折叠消息 hash 集（build_context 据此当轮防召回——刚折叠即召回
        # 会让折叠白做；下轮起窗口滑走、恢复正常语义召回）。增量路径只对尾部
        # 计算（冻结头不重复计入）。
        kept_contents = {m.get("content", "") for m in compaction.window}
        self._last_folded_hashes = {
            self._windowChunkHash(m)
            for m in fold_source
            if m.get("content", "") not in kept_contents
        }
        if state is not None:
            state["folded_hashes"] = set(self._last_folded_hashes)
        # 零丢失判据的消费点：折叠发生即对归档对账，读数并进
        # get_context_health()["fold_integrity"]。
        from neurova.context.fold_integrity import verifyOrchestratorFoldIntegrity

        # `__new__` 直构路径（测试/工具）不跑 __init__、没有 `_context_health`：
        # 读数面按需建一份（空形状取 `_emptyContextHealth()` 单源）。
        health = getattr(self, "_context_health", None)
        if health is None:
            health = self._context_health = self._emptyContextHealth()
        health["fold_integrity"] = verifyOrchestratorFoldIntegrity(self)

        # 更新跨轮缓存（摘要失败时保留旧摘要，下次重试增量）。
        # P1-2：只有**新**摘要才能推进覆盖记账（防把新增消息谎报为已覆盖）。
        coveredDelta: List[str] = []
        if compaction.summary and compaction.summary_is_fresh:
            cache["last_count"] = len(msgs)
            from neurova.context_pool import ContextInput, ContextSource

            # 标记本轮仍被折叠的消息为已覆盖（凡未出现在新窗口的），
            # 并同批收集这一代的 covers（hash + 轮次 id）。
            # 轮次 id 的派生与归档侧**同源**（`assign_turn_ids`）。
            kept_set = {m["content"] for m in compaction.window}
            coveredNow: List[str] = []
            turnIdsNow: List[str] = []
            for m, turnId in assign_turn_ids(fold_source):
                if m.get("content", "") in kept_set:
                    continue
                fingerprint = self._windowChunkHash(m)
                cache["covered"].add(fingerprint)
                coveredNow.append(fingerprint)
                turnIdsNow.append(turnId)
            coveredDelta = coveredNow
            # T-11a/T-11b：新摘要推进代际栈（旧摘要降一层）并写进池带 covers。
            self._advanceFoldGeneration(
                cache, compaction.summary, covers=coveredNow, turnIds=turnIdsNow,
                session_key=session_key, scope=cache.get("_turn_scope"),
            )
        elif compaction.compacted_count > 0 and summarize is not None:
            # T-11e：本轮摘要失败（或没轮到它）。折叠发生了，但覆盖账**不推进**
            # （T-05 同族：不给折叠缓存记假账），批次交后台补做。
            worker = self.foldRollupWorker()
            if worker is not None:
                kept_set = {m["content"] for m in compaction.window}
                coversNow: List[str] = []
                turnsNow: List[str] = []
                droppedMsgs: List[dict] = []
                for m, turnId in assign_turn_ids(fold_source):
                    if m.get("content", "") in kept_set:
                        continue
                    coversNow.append(self._windowChunkHash(m))
                    turnsNow.append(turnId)
                    droppedMsgs.append(m)
                worker.dispatch(
                    sessionKey=session_key,
                    summarize=summarize,
                    droppedMsgs=droppedMsgs,
                    covers=coversNow,
                    turnIds=turnsNow,
                    lastCount=len(msgs),
                )

        # B5：折叠落地即记增长基线（下次增长门以此次为准）
        cache["last_fold_tokens"] = total_tokens
        cache["last_fold_msgs"] = len(msgs)
        # S6'：基线随会话时间线持久化（重启后重放恢复，冷却重建同模式）
        self._persistFoldBaseline(
            cache,
            session_key,
            coveredDelta,
            reason=decision.reason,
        )

        if incremental:
            # B2 视图 = 冻结头（重渲染：新代已入阶梯）+ 尾部保留原文。
            # 头部渲染以**整预算**为 region 基准（与尾部实占解耦）——同一批代际
            # 在两次折叠之间逐字节复用，这正是前缀缓存存活的判据。
            # 新代摘要行由阶梯统一渲染（head_rows 已含全部代际），compaction
            # 里的那行不再重复拼入——否则最新一代在视图里出现两次。
            head_rows = self._renderFrozenHead(cache, budget_tokens, session_key=session_key)
            cache["frozen_head_rows"] = head_rows
            keptTail = [
                m
                for m in compaction.window
                if not (
                    (m or {}).get("role") == "system"
                    and "早期对话摘要" in str((m or {}).get("content", ""))
                )
            ]
            window = head_rows + keptTail
            if not compaction.summary:
                # 尾部摘要缺席（摘要器缺失/失败/防抖免调）：补尾部静态桩。
                # 桩文本用通用形态、不复述冻结头摘要——防抖轮的覆盖账未推进，
                # 复述旧摘要会谎报"新滑入的消息已被摘要覆盖"（P1-2 同族）。
                stub = (
                    f"[早期对话摘要] （近期 {compaction.compacted_count} 条消息已折叠以控制上下文预算；"
                    "如需细节请让我检索历史记忆。）"
                )
                window = head_rows + [{"role": "system", "content": stub}] + keptTail
        else:
            window = compaction.window
            if compaction.compacted_count > 0 and not compaction.summary:
                # 摘要器缺失/失败：注入静态折叠桩（或沿用既有摘要），不静默丢上下文
                existing = cache.get("summary", "")
                stub = (
                    f"[早期对话摘要] {existing}"
                    if existing
                    else (
                        f"[早期对话摘要] （早期 {compaction.compacted_count} 条消息已折叠以控制上下文预算；"
                        "如需细节请让我检索历史记忆。）"
                    )
                )
                window = [{"role": "system", "content": stub}] + window

            # T-11d：把这一代的 `covers_ref` 内联进摘要行 —— 模型据此**确定性**下钻。
            window = self._inlineCoversRef(window, cache, session_key=session_key)
            # T-11c：把唯一那行摘要换成**按距离几何退避的多档概览**（近细远粗）。
            window = self._assembleResolutionLadder(window, cache, budget_tokens, session_key=session_key)
            # B2：整窗折叠后也缓存冻结头（下次零折叠轮直接复用）
            cache["frozen_head_rows"] = self._renderFrozenHead(cache, budget_tokens, session_key=session_key)

        # SC-1/SC-8：保护尾段（边界锚点/活跃教训引用原文）原样保留在视图尾部
        # ——它们从未进折叠区（fold_source 已切除），此处只接回视图，不重复入池。
        if carry_msgs:
            window = window + carry_msgs

        logger.info(
            "[WINDOW_COMPACT] 窗口折叠: %d msgs → %d（%s，reason=%s，折叠 %d 条, token %d → %d, LLM摘要=%s）",
            len(msgs),
            len(window),
            "增量" if incremental else "整窗",
            decision.reason,
            compaction.compacted_count,
            compaction.tokens_before,
            compaction.tokens_after,
            bool(compaction.summary),
        )
        return window


    def _phaseSuppressionSignal(self, sessionKey: Optional[str]) -> Dict[str, Any]:
        """SC-1 相位信号：run 生命周期只读（"子任务进行中"的权威源 = agent_run_ledger）。

        任何失败按无相位处理（抑制信号缺席 = 行为与改前一致）。
        SC-4 基准开关：`NEUROVA_FOLD_PHASE_SUPPRESS=0` 关闭相位抑制
        （对照臂"增长门不带相位抑制"）；默认开（生产行为不变）。
        """
        import os as _os

        if _os.environ.get("NEUROVA_FOLD_PHASE_SUPPRESS", "1") == "0":
            return {"active": False, "subtaskRuns": 0}
        try:
            from neurova.core.agent_run_ledger import activeRunPhaseSignal

            return activeRunPhaseSignal(sessionKey) or {}
        except Exception:  # noqa: BLE001 - 信号不可得按无相位处理（保守回退）
            return {}


    def _stuckSuppressionSignal(self) -> Dict[str, Any]:
        """SC-2 卡住信号：只读现成元认知读数，不新造卡住检测器。

        命中条件（对照文档 §9.4 SC-2）= 活跃 avoid_tool 教训
        （SelfModelEngine，check_tool_advisory 同源）∨ 工具失败率超阈
        （MetaLedger.tool_success_rates）。两条账纪律（§9.5 第 2 条）：
        折叠侧对台账只读，不写任何事件。
        """
        signal: Dict[str, Any] = {"hit": False, "reason": None, "avoid_tools": [], "low_tools": []}
        agentId = getattr(getattr(getattr(self, "_agent", None), "config", None), "agent_id", None)
        if not isinstance(agentId, str) or not agentId:
            return signal
        advisories: Dict[str, Any] = {}
        try:
            from neurova.cognitive_layers.meta_cognition_layer.self_model import (
                get_self_model_engine,
            )

            advisories = get_self_model_engine(agentId).active_tool_advisories() or {}
        except Exception:  # noqa: BLE001 - 教训读数不可得按无教训处理
            advisories = {}
        rates: Dict[str, float] = {}
        try:
            from neurova.cognitive_layers.meta_cognition_layer.ledger import get_meta_ledger

            rates = get_meta_ledger().tool_success_rates(agentId) or {}
        except Exception:  # noqa: BLE001 - 失败率读数不可得按健康处理
            rates = {}
        from neurova.context.fold_trigger import stuckSuppressionHit

        hit = stuckSuppressionHit(
            avoidToolActive=bool(advisories), toolSuccessRates=rates
        )
        lowTools = sorted(
            tool for tool, rate in (rates or {}).items() if isinstance(rate, (int, float)) and (1.0 - float(rate)) > 0.5
        )
        signal.update(
            {
                "hit": bool(hit),
                "reason": "avoid_tool" if advisories else ("tool_failure" if hit else None),
                "avoid_tools": sorted(str(t) for t in advisories),
                "low_tools": lowTools,
            }
        )
        return signal


    def _resolveProviderFamily(self, model: str) -> str:
        """当前模型在 provider 注册表里的服务商族（openai/anthropic/...）。

        注册表是"这个模型由哪家服务商供给"的现成单源；查无此模型返回空串，
        由判据层按模型名家族别名兜底——本层不另写一份模型→家族映射。
        """
        try:
            from neurova.llm.provider_manager import get_provider_manager

            cfg = get_provider_manager().get_provider_for_model(model)
            return str(getattr(cfg, "provider", "") or "") if cfg else ""
        except (ImportError, RuntimeError, OSError, ValueError) as e:
            # 只吞“注册表不可得/配置不可用”这类环境故障；NameError/AttributeError
            # 是编码错误，必须冒到测试面上（N-01 后续收窄，2026-12-11）。
            logger.debug("provider 家族解析失败，按无元数据处置: %s", e)
            return ""


    def _cacheBreakEvenSignal(self, decision, cache: dict, modelName: str) -> Dict[str, Any]:
        """P0-1：缓存盈亏平衡闸信号（判据单源 compression_economics，本层只取现场量）。

        现场量口径（全部取代码里实际已有的量；某项拿不到即按"无元数据"不拦，
        默认行为不变，不为了喂判据编数）：
        - pricing：当前模型 → provider 注册表服务商族 → 计价元数据；注册表查无
          此模型时以模型名交判据层按家族别名兜底。
        - tokens_saved_per_call：增长门本轮拟折叠的增量 = decision.growth_tokens
          （折叠落地后视图每次调用少带这部分；实际折叠量由 compact_window 定，
          此处不预演）。
        - invalidation_tokens：现存冻结头（frozen_head_rows）的 token 量——折叠
          重渲染头部代际会使这段已存活前缀缓存失效；无冻结头（首折）记 0。
        - remaining_steps：工具轮预算单源 resolveToolRoundBudget()——折叠发生在
          轮首装配，本轮内后续模型调用至多该预算次。
        """
        readout = self._contextHealthSlot("cache_break_even")
        try:
            from neurova.context.compression_economics import (
                evaluateCacheBreakEven,
                getProviderCachePricing,
            )
            from neurova.context.window_compactor import estimate_window_tokens

            providerKey = self._resolveProviderFamily(modelName) or modelName
            pricing = getProviderCachePricing(providerKey)
            headRows = cache.get("frozen_head_rows") or []
            headTokens = (
                estimate_window_tokens(headRows, model_id=modelName) if headRows else 0
            )
            readout.update(
                {
                    "model": modelName,
                    "provider": providerKey,
                    "tokens_saved_per_call": int(decision.growth_tokens),
                    "invalidation_tokens": int(headTokens),
                    "defer": False,
                    "reason": "no_pricing",
                    "last_error": None,
                }
            )
            if pricing is None:
                return {"defer": False, "reason": "no_pricing"}
            try:
                from neurova.agent.loops.turn_run_state import resolveToolRoundBudget

                remainingSteps = int(resolveToolRoundBudget())
            except Exception as e:  # noqa: BLE001 - 剩余步数不可得按数据不足不拦
                logger.debug("工具轮预算不可得，缓存闸按无元数据处置: %s", e)
                return {"defer": False, "reason": "no_pricing"}
            verdict = evaluateCacheBreakEven(
                remaining_steps=remainingSteps,
                tokens_saved_per_call=int(decision.growth_tokens),
                invalidation_tokens=int(headTokens),
                pricing=pricing,
            )
            readout.update(
                {
                    "remaining_steps": remainingSteps,
                    "savings": round(float(verdict.savings), 6),
                    "rewrite_cost": round(float(verdict.rewrite_cost), 6),
                    "defer": bool(verdict.defer),
                    "reason": verdict.reason,
                }
            )
            return {"defer": bool(verdict.defer), "reason": verdict.reason}
        except Exception as e:  # noqa: BLE001 - 判据链路失败按不拦处置（默认行为不变），读数留痕
            readout["last_error"] = str(e)
            readout["reason"] = "no_pricing"
            logger.debug("缓存盈亏平衡闸解析失败，按不拦处置: %s", e)
            return {"defer": False, "reason": "no_pricing"}


    def _activeLessonMetas(self) -> List[dict]:
        """SC-8：活跃教训元数据快照（MetaLedger 只读；任何失败按无教训处理）。"""
        try:
            agentId = getattr(getattr(getattr(self, "_agent", None), "config", None), "agent_id", None)
            if not isinstance(agentId, str) or not agentId:
                return []
            from neurova.cognitive_layers.meta_cognition_layer.ledger import get_meta_ledger

            records = get_meta_ledger().list_records(agent_id=agentId, page=1, size=20, kind="lesson")
            return [
                dict(it.get("metadata") or {})
                for it in (records.get("items") or [])
                if it.get("kind") == "lesson"
            ]
        except Exception:  # noqa: BLE001 - 教训读数不可得按无教训处理（不豁免）
            return []


    def _softProtectFoldSource(
        self, foldSource: list, *, phaseActive: bool, lessons: List[dict]
    ) -> tuple:
        """SC-1/SC-8 软保护切分：折叠只取保护边界之前的区间（纯切分，不改判定）。

        - SC-1 相位命中：推导边界锚点（最后一条消息/当前工具调用对）不入折叠区；
        - SC-8 活跃教训：被引用原文从最早命中处起整段不入折叠区（保留区是
          尾段，时序不打乱）。
        返回 (可折前缀, 保护尾段)；保护尾段由调用方接回视图尾部。
        """
        from neurova.context.fold_trigger import derivationAnchorCount, lessonProtectedStart

        source = list(foldSource or [])
        n = len(source)
        keepFrom = n
        if phaseActive:
            keepFrom = min(keepFrom, n - derivationAnchorCount(source))
        keepFrom = min(keepFrom, lessonProtectedStart(source, lessons))
        if keepFrom <= 0:
            return [], source
        return source[:keepFrom], source[keepFrom:]


    def _recordFoldSuppression(self, kind: str, detail: Dict[str, Any]) -> None:
        """软抑制/保护命中读数（fold_suppression 槽）——抑制必须可见，不留静默。"""
        slot = self._contextHealthSlot("fold_suppression")
        slot[f"{kind}_hits"] = int(slot.get(f"{kind}_hits") or 0) + 1
        if kind == "stuck":
            slot["last_stuck_reason"] = str((detail or {}).get("reason") or "unknown")
        if kind == "protected_all":
            slot["lesson_protected_last"] = int((detail or {}).get("carried") or 0)


    def _latestReflectionCursor(self) -> Optional[dict]:
        """最近一次反思编译游标（MetaLedger **只读**；任何失败返回 None）。

        两条账纪律（对照文档 §9.5 第 2 条）：折叠侧对台账只读——只 SELECT
        游标，不写任何事件/记录；折叠状态不进反思输入。身份只取真串
        （测试替身的 agent_id 不是真串，不得拿去查台账，与 metacog 注入同纪律）。
        """
        try:
            agent = getattr(self, "_agent", None)
            agentId = getattr(getattr(agent, "config", None), "agent_id", None)
            if not isinstance(agentId, str) or not agentId:
                return None
            from neurova.cognitive_layers.meta_cognition_layer.ledger import get_meta_ledger

            return get_meta_ledger().lastReflectionCursor(agentId)
        except Exception:  # noqa: BLE001 - 游标不可得按无反思处理（保守回退）
            return None


    def _refreshReflectionWatermark(self, cache: dict, msgCount: int) -> None:
        """记录「最近一次反思编译时窗口已有多少条消息」（SC-7 水印）。

        编译覆盖的消息区间台账不可得，取**保守近似**：反思只在轮间跑
        （post_chat_pipeline 轮末触发），反思后首轮建图的 conversation_context
        尚未混入反思之后的新消息——该轮窗口长度即「最近反思时刻之前的更早
        消息」条数。游标不变不重记；游标消失（记录被裁剪/台账不可读）即撤销
        水印——对齐信号缺席时行为与改前逐字一致。
        """
        cursor = self._latestReflectionCursor()
        cursorAt = (cursor or {}).get("created_at")
        if cursorAt:
            if cursorAt != cache.get("reflect_cursor_at"):
                cache["reflect_cursor_at"] = cursorAt
                cache["reflect_watermark_msgs"] = max(0, int(msgCount))
                logger.info(
                    "[WINDOW_COMPACT] SC-7 反思游标更新：水印 %d 条（compiled_at=%s，last_event_id=%s）",
                    max(0, int(msgCount)), cursorAt, (cursor or {}).get("last_event_id"),
                )
        elif cache.get("reflect_cursor_at"):
            cache.pop("reflect_cursor_at", None)
            cache.pop("reflect_watermark_msgs", None)


    def _capFoldBudgetByReflection(
        self,
        foldBudget: int,
        foldSource: list,
        *,
        startOffset: int,
        cache: dict,
        targetRatio: float,
    ) -> int:
        """SC-7：把折叠预算压到「保留区 = 反思边界之后」——候选排序信号。

        已编译事件对应的更早消息（水印之内、未覆盖尾段头部的部分）本轮直接
        进折叠候选。切点与预算算术单源在 fold_trigger（`reflectionFoldCutIndex`
        / `reflectionAlignedFoldBudget`），本层不另写同义条件（教义第 6 条）。
        触发判定（decideFoldTrigger）不受影响；无水印或切点为 0 时原预算
        原样返回（行为与改前一致）。
        """
        watermark = cache.get("reflect_watermark_msgs")
        if not watermark:
            return foldBudget
        from neurova.context.fold_trigger import (
            reflectionAlignedFoldBudget,
            reflectionFoldCutIndex,
        )

        sourceLen = len(foldSource or [])
        offset = max(0, int(startOffset))
        distilled = max(0, min(int(watermark), offset + sourceLen) - offset)
        cut = reflectionFoldCutIndex(rest_len=sourceLen, distilled_len=distilled)
        if cut <= 0:
            return foldBudget
        from neurova.context.window_compactor import estimate_window_tokens

        keptTokens = estimate_window_tokens(foldSource[cut:])
        capped = reflectionAlignedFoldBudget(
            plain_fold_budget=foldBudget, kept_tokens=keptTokens, target_ratio=targetRatio
        )
        if capped < foldBudget:
            logger.info(
                "[WINDOW_COMPACT] SC-7 反思对齐：已提炼区 %d 条提前入折叠候选（水印 %d，保留区 %d token，预算 %d→%d）",
                cut, int(watermark), keptTokens, int(foldBudget), capped,
            )
        return capped
