# -*- coding: utf-8 -*-
"""ChatPipeline 上下文压缩、失败冷却与溢出恢复。"""
from typing import Any, Dict, List, Optional

from neurova.agent.chat_context import ChatContext
from neurova.agent.turn_origin import TurnOrigin, resolve_turn_origin
from neurova.core.logger import get_logger

logger = get_logger(__name__)

# S6 压缩纪律：压缩视图里保留原文的最新工具结果条数。
_COMPACT_TOOL_KEEP_RECENT = 2

# S15 压缩失败冷却：从时间线重建冷却态时的重放窗口。
_COOLDOWN_REPLAY_LIMIT = 100


class ChatCompactionMixin:
    """压缩、冷却与溢出恢复行为。"""

    def _resolveContextBudget(self) -> Optional[int]:
        """本轮上下文预算（模型窗口，输入+输出总容量）。

        统一走 llm_router.resolveModelContextWindowDetail（provider 元数据 →
        预设/静态目录）；未知模型返回 None——不设输入预算闸门（fail-open）。
        """
        try:
            from neurova.llm.llm_router import resolveModelContextWindowDetail

            llmConfig = getattr(self.config, "llm_config", None)
            model = str(getattr(llmConfig, "model", "") or "")
            providerId = str(
                getattr(self.config, "llm_provider", "")
                or getattr(self.config, "provider_id", "")
                or getattr(llmConfig, "provider_id", "")
                or ""
            )
            window, _source = resolveModelContextWindowDetail(model, providerId)
            return int(window) if window and int(window) > 0 else None
        except Exception:
            logger.debug("上下文预算解析失败（跳过主动压缩）", exc_info=True)
            return None

    def _contextCompactionTarget(self, tokensBefore: int) -> int:
        """压缩目标预算：已知窗口取触发线（预算×CONTEXT_COMPACT_TRIGGER_RATIO，
        压缩器内部再按比例折叠）；未知窗口按当前体量的具名份额兜底。"""
        from neurova.context_pool import (
            CONTEXT_COMPACT_FALLBACK_TARGET_SHARE,
            CONTEXT_COMPACT_TRIGGER_RATIO,
        )

        budget = self._resolveContextBudget()
        if budget:
            return max(1, int(budget * CONTEXT_COMPACT_TRIGGER_RATIO))
        return max(1, int(tokensBefore * CONTEXT_COMPACT_FALLBACK_TARGET_SHARE))

    @staticmethod
    def _projectStaleToolResults(msgs: List[Dict]) -> List[Dict]:
        """压缩前的工具结果有界投影：老工具载荷换成 ≤ 上限的投影 + 句柄。

        - 与既有折叠/UUID 句柄机制合流：句柄（tool_call_id）随投影携带，
          指向可经 recall_history 直取的原文；
        - 失败结果不折叠（既有纪律：诊断正文是模型自我纠正的依据）；
        - 最新 _COMPACT_TOOL_KEEP_RECENT 条工具结果保留原文（近期上下文完整）；
        - 只投影本轮待发视图，不改会话盘（原始消息永不删除）。
        """
        from neurova.tool_executor import (
            TOOL_RESULT_PROJECTION_CHARS,
            projectToolResult,
            toolResultLooksFailed,
        )

        toolPositions = [
            i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "tool"
        ]
        if not toolPositions:
            return msgs
        keepFrom = (
            toolPositions[-_COMPACT_TOOL_KEEP_RECENT]
            if len(toolPositions) >= _COMPACT_TOOL_KEEP_RECENT
            else toolPositions[0]
        )
        out = list(msgs)
        for i in toolPositions:
            if i >= keepFrom:
                continue
            row = out[i]
            content = str(row.get("content", "") or "")
            if len(content) <= TOOL_RESULT_PROJECTION_CHARS:
                continue
            if toolResultLooksFailed(content):
                continue
            out[i] = {
                **row,
                "content": projectToolResult(
                    content,
                    success=True,
                    tool_name=str(row.get("name") or row.get("tool_name") or ""),
                    call_id=str(row.get("tool_call_id") or ""),
                ),
            }
        return out

    async def _compactTurnContext(self, ctx: ChatContext, *, reason: str,
                                  targetBudget: Optional[int] = None) -> bool:
        """对本轮待发上下文执行一次压缩（严格变小守卫 + 事件化落盘）。

        - system 消息整段保留（角色契约），只对非 system 区做预算折叠；
        - 压缩后必须严格变小，否则 CompactionNotShrinkingError 显式报错
          （溢出重试路径据此拒绝重发）；
        - 压缩事件经 session_manager 既有公开接口落会话时间线，并随既有
          会话事件通道下发通知；原始会话消息永不删除（视图级压缩）；
        - targetBudget：折叠目标预算（S15 软目标路径传触发线）；缺省按
          硬预算取触发线（_contextCompactionTarget 既有语义）。

        Returns:
            是否实际压缩（False = 无可折叠/未超预算）。
        """
        from neurova.context.window_compactor import compact_window
        from neurova.context_pool import (
            assertCompactionShrinks,
            buildCompressionEvent,
            estimateContextTokens,
            persistCompressionEvent,
        )

        msgs = list(ctx.context or [])
        if not msgs:
            return False
        systemMsgs = [m for m in msgs if isinstance(m, dict) and m.get("role") == "system"]
        nonSystem = [m for m in msgs if not (isinstance(m, dict) and m.get("role") == "system")]
        if not nonSystem:
            return False

        projected = self._projectStaleToolResults(nonSystem)
        # 严格变小的比对口径必须**同一样本**：压缩前 = 完整原上下文（含 system），
        # 压缩后 = system + 折叠窗。只拿非 system 区比对会把 system 体积算成
        # "越压越大"（live-verify 实测 7446→17126 假阳性即此根因）。
        tokensBefore = estimateContextTokens(msgs)
        if targetBudget is not None and int(targetBudget) > 0:
            budget = int(targetBudget)
        else:
            budget = self._contextCompactionTarget(tokensBefore)

        # 摘要桥与 manual_compact 同源（ContextOrchestrator 的池侧摘要通道）；
        # 桥不可用时退化为纯结构折叠（尾保留），压缩事实照常落盘。
        summarizer = None
        try:
            summarizer = self.context_orchestrator._build_window_summarizer()
        except Exception:
            logger.debug("摘要桥不可用（退化纯结构折叠）", exc_info=True)

        compaction = await compact_window(
            projected,
            budget,
            summarize=summarizer,
            summary_max_retries=0,
            summary_call_budget=1,
            # 压缩纪律·图像分档裁剪（reference_af P1-6）：先摘 keep 窗外旧图，
            # 能靠裁图放下就不折叠文本；keep 窗按当前模型上下文窗口分档。
            image_keep_window=self._resolveImageKeepWindow(),
        )
        if compaction is None:
            return False

        newWindow = systemMsgs + list(compaction.window)
        tokensAfter = estimateContextTokens(newWindow)
        assertCompactionShrinks(tokensBefore, tokensAfter)

        event = buildCompressionEvent(
            projected, compaction.window,
            summary=str(getattr(compaction, "summary", "") or ""),
            reason=reason,
        )
        event.tokensBefore = tokensBefore
        event.tokensAfter = tokensAfter
        ctx.context = newWindow

        persistCompressionEvent(
            self.session_manager,
            getattr(self.config, "agent_id", "") or "default",
            ctx.session_id or "default",
            event,
        )
        self._resetCompactionCooldown(ctx)
        self._emitCompressionNotice(ctx, event)
        logger.info(
            "[CTX_COMPACT] %s: session=%s 折叠 %d 条 摘图 %d 张，token %d → %d",
            reason, ctx.session_id, event.foldedCount,
            int(getattr(compaction, "images_stripped", 0) or 0),
            tokensBefore, tokensAfter,
        )
        return True

    async def _autoCompactContextIfNeeded(self, ctx: ChatContext) -> bool:
        """S6 主动压缩：估算 token 越过 预算×CONTEXT_COMPACT_TRIGGER_RATIO 即折叠。

        S15 增量：
        - 失败冷却：冷却期内跳过自动触发（手动 /compact 不受限——命令轮经
          command_dispatched 短路本就不会走到这里）；
        - 子代理软目标：member 会话（turn_origin 单源识别）软目标低于硬触发线
          时按软目标先压缩，防止 member 长任务把上下文顶到模型上限。

        与手动 /compact 共存：命令轮经 command_dispatched 短路（本方法位于
        LLM 步，命令轮不会走到）；同轮已压缩过不再重复（轮次 metadata 标记）。
        """
        if isinstance(ctx.metadata, dict) and ctx.metadata.get("context_auto_compacted"):
            return False
        cooldown = self._compactionCooldownState(ctx)
        if cooldown.isCooling():
            logger.info(
                "[CTX_COMPACT] 冷却期内跳过主动压缩: session=%s 剩余 %.1fs",
                ctx.session_id, cooldown.remainingSeconds(),
            )
            return False
        budget = self._resolveContextBudget()
        if not budget:
            return False
        from neurova.context_pool import CONTEXT_COMPACT_TRIGGER_RATIO, estimateContextTokens

        threshold = max(1, int(budget * CONTEXT_COMPACT_TRIGGER_RATIO))
        triggerReason = "threshold"
        # S15 子代理软目标：member 会话软目标低于硬触发线时先于硬预算压缩
        #（min 语义——软目标永远不得把触发线抬到硬线之上）。
        if resolve_turn_origin(ctx.metadata) == TurnOrigin.SWARM:
            from neurova.agent.swarm import SUBAGENT_CONTEXT_SOFT_TARGET_TOKENS

            softTarget = int(SUBAGENT_CONTEXT_SOFT_TARGET_TOKENS)
            if 0 < softTarget < threshold:
                threshold = softTarget
                triggerReason = "soft_target"
        if estimateContextTokens(ctx.context or []) < threshold:
            return False
        logger.info(
            "[CTX_COMPACT] 主动压缩触发: session=%s 预算=%d 触发线=%d（%s）",
            ctx.session_id, budget, threshold, triggerReason,
        )
        try:
            # 触发线同时作为折叠目标（软目标场景压缩器直接折到软目标，
            # 否则折叠目标仍是硬预算、压缩器无可折叠）。
            compacted = await self._compactTurnContext(
                ctx, reason=triggerReason, targetBudget=threshold,
            )
        except Exception:
            # S15：主动压缩失败计入递增冷却后原样上抛（外层不阻断本轮）。
            self._recordCompactionFailure(ctx, reason=triggerReason)
            raise
        if compacted:
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["context_auto_compacted"] = True
        return compacted

    async def _callAgentLoopWithOverflowGuard(self, ctx: ChatContext,
                                              tools_for_llm: Optional[List]) -> str:
        """S6 溢出兜底：provider 溢出错误族 → 压缩 → 重试一次。

        loop 层（openai_loop._resumeAfterOverflow）已处理流内可恢复的溢出；
        这里兜的是逃逸到管线的溢出（legacy 路径 / 流中途溢出 / loop 熔断上抛）。
        压缩不严格变小 → CompactionNotShrinkingError 显式报错拒绝重发（防越压
        越大循环）；重试仍溢出原样上抛（不二次重试）。
        S15：压缩失败或重试仍溢出计入递增冷却（本路径不设冷却门——provider
        已拒绝请求时压缩是唯一恢复路径，但其失败照常记账）。
        """
        try:
            return await self._call_agent_loop(ctx, tools_for_llm)
        except Exception as exc:  # noqa: BLE001 - 按溢出错误族分流
            from neurova.context.recovery import is_context_overflow_error

            if not is_context_overflow_error(exc):
                raise
            if isinstance(ctx.metadata, dict) and ctx.metadata.get("context_overflow_retried"):
                raise  # 重试仍溢出：诚实上抛（防循环）
            # C3（overflow 恢复纪律）：已有可见输出（流式半截已让出）则不静默
            # 重放——先发 reset 语义的 retry 事件让消费方清空半截（与流内切换
            # 同一协议），再压缩重试；非流式产出未出管线，无需该信号。
            if str(getattr(ctx, "partial_reply", "") or "").strip():
                _emitter = self._resolveEventEmitter(ctx)
                if _emitter is not None:
                    try:
                        _emitter("retry", {
                            "phase": "overflow_retry", "reset": True,
                            "reason": "context_overflow",
                        })
                    except Exception as e:  # noqa: BLE001 - 信号失败不阻断恢复
                        logger.debug("overflow retry reset 事件发射失败: %s", e)
            logger.warning("[CTX_COMPACT] 管线级溢出兜底: %s", exc)
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["context_overflow_retried"] = True
            try:
                compacted = await self._compactTurnContext(ctx, reason="overflow_retry")
            except Exception:
                self._recordCompactionFailure(ctx, reason="overflow_retry")
                raise
            if not compacted:
                raise  # 无可折叠内容，恢复无意义——不吞原错误
            try:
                return await self._call_agent_loop(ctx, tools_for_llm)
            except Exception as retryExc:  # noqa: BLE001 - 重试仍溢出先记账再上抛
                if is_context_overflow_error(retryExc):
                    self._recordCompactionFailure(ctx, reason="overflow_retry")
                raise

    def _resolveEventEmitter(self, ctx: ChatContext):
        """事件发射器解析单源：ctx.event_emitter 属性优先，其次 metadata 注入。"""
        emitter = getattr(ctx, "event_emitter", None)
        if not callable(emitter) and isinstance(ctx.metadata, dict):
            candidate = ctx.metadata.get("event_emitter")
            if callable(candidate):
                emitter = candidate
        return emitter if callable(emitter) else None

    def _emitCompressionNotice(self, ctx: ChatContext, event: Any) -> None:
        """压缩通知随既有会话事件通道下发（console 桥 upstream_status 透传）。

        复用既有透传型事件类（新增一类 phase=context_compacted 通知），载荷含
        cutoffIndex/摘要；前端轻提示由前端专项消费，不在本批。
        """
        emitter = self._resolveEventEmitter(ctx)
        if emitter is None:
            return
        try:
            emitter("upstream_status", {"phase": "context_compacted", **event.to_dict()})
        except Exception:  # noqa: BLE001 - 通知发不出去不阻断对话
            logger.debug("压缩通知发射失败（忽略）", exc_info=True)

    def _emitCooldownNotice(self, ctx: ChatContext, *, consecutiveFailures: int,
                            cooldownSeconds: int, reason: str) -> None:
        """S15 冷却通知：复用 context_compacted 同形态（upstream_status 透传，
        phase=context_compact_cooldown 区分），前端消费不在本批。"""
        emitter = self._resolveEventEmitter(ctx)
        if emitter is None:
            return
        try:
            emitter("upstream_status", {
                "phase": "context_compact_cooldown",
                "consecutiveFailures": int(consecutiveFailures),
                "cooldownSeconds": int(cooldownSeconds),
                "reason": str(reason or ""),
            })
        except Exception:  # noqa: BLE001 - 通知发不出去不阻断对话
            logger.debug("冷却通知发射失败（忽略）", exc_info=True)

    def _compactionCooldownState(self, ctx: ChatContext):
        """按会话取冷却状态（内存缓存；首见会话从时间线重建——重启不丢）。"""
        from neurova.context_pool import rebuildCompactionCooldown

        key = str(ctx.session_id or "default")
        state = self._compactionCooldowns.get(key)
        if state is None:
            events = []
            try:
                events = self.session_manager.read_timeline(
                    getattr(self.config, "agent_id", "") or "default",
                    key,
                    limit=_COOLDOWN_REPLAY_LIMIT,
                ) or []
            except Exception:  # noqa: BLE001 - 时间线读不到按无历史处理
                logger.debug("冷却态时间线读取失败（按无历史处理）", exc_info=True)
            state = rebuildCompactionCooldown(events)
            self._compactionCooldowns[key] = state
        return state

    def _recordCompactionFailure(self, ctx: ChatContext, *, reason: str) -> None:
        """S15 失败冷却入口：递增冷却 + 事件落时间线 + 事件通道可见。

        冷却期内自动触发被跳过（_autoCompactContextIfNeeded），手动 /compact
        不受限；状态随会话持久（时间线事实源），进程重启经重建不丢。
        """
        from neurova.context_pool import persistCompactionCooldownEvent

        state = self._compactionCooldownState(ctx)
        step = state.enterCooldown()
        persistCompactionCooldownEvent(
            self.session_manager,
            getattr(self.config, "agent_id", "") or "default",
            str(ctx.session_id or "default"),
            consecutiveFailures=state.consecutiveFailures,
            cooldownSeconds=step,
            reason=reason,
        )
        self._emitCooldownNotice(
            ctx,
            consecutiveFailures=state.consecutiveFailures,
            cooldownSeconds=step,
            reason=reason,
        )
        logger.warning(
            "[CTX_COMPACT] 压缩失败进入冷却: session=%s 连续第 %d 次失败，冷却 %ds（%s）",
            ctx.session_id, state.consecutiveFailures, step, reason,
        )

    def _resetCompactionCooldown(self, ctx: ChatContext) -> None:
        """S15 压缩成功复位：该会话失败计数归零（时间线上的压缩事件即复位标记）。"""
        key = str(ctx.session_id or "default")
        state = self._compactionCooldowns.get(key)
        if state is not None:
            state.resetOnSuccess()
