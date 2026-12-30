# -*- coding: utf-8 -*-
"""ChatPipeline LLM 调用、任务画像、续写与传统 fallback。"""
from typing import Any, Dict, List, Optional

from neurova.agent import continuation_rounds, legacy_call
from neurova.agent.chat_context import ChatContext
from neurova.agent.continuation_hint import isApiConfigError
from neurova.core.logger import get_logger

logger = get_logger(__name__)


_THINKING_DIRECTIVES: Dict[str, str] = {
    "light": "【回答模式：简洁速答】跳过冗长分析与铺垫，直接给出要点式简短回答（尽量不超过 5 句话）。不要展示思考过程，除非用户明确要求。",
    "deep": (
        "【回答模式：深度思考】请进行充分、严谨的分析后再作答：先拆解问题与约束条件，"
        "从多角度权衡取舍，必要时分步骤论证、给出依据，并主动指出风险与替代方案；"
        "输出结构化、深入、可执行的完整回答。"
    ),
}


_thinking_directive_aliases: Dict[str, str] = {
    "light": "light",
    "low": "light",
    "min": "light",
    "standard": "",
    "medium": "",
    "deep": "deep",
    "high": "deep",
    "max": "deep",
}


def _thinking_directive(effort: Optional[str]) -> str:
    """思考程度 → 注入系统提示的指令文本。

    兼容旧三档 light/standard/deep 与模型级推理等级 low/medium/high/max；
    standard/medium/未知/None 返回空（不注入）。
    """
    normalized = _thinking_directive_aliases.get((effort or "").strip().lower(), "")
    return _THINKING_DIRECTIVES.get(normalized, "")


_TRUNCATED_FINISH_REASONS = frozenset({"length", "max_tokens"})


def _is_length_truncated(finish_reason: Any) -> bool:
    return str(finish_reason or "").strip().lower() in _TRUNCATED_FINISH_REASONS


def _recordFinishReason(ctx: Any, finish_reason: Any) -> None:
    metadata = getattr(ctx, "metadata", None)
    if isinstance(metadata, dict):
        metadata["finish_reason"] = str(finish_reason or "")


def _recordFinishOutcome(finish_reason: Any) -> None:
    """把模型 content_filter 完成态记成可核的拒答事件；其他完成态不猜。"""
    if str(finish_reason or "").strip().lower() != "content_filter":
        return
    try:
        from neurova.knowledge.retrieval_metrics import get_retrieval_metrics

        get_retrieval_metrics().recordOutcome("model_refusal")
    except Exception as exc:  # noqa: BLE001 - 观测副路径失败不影响回复
        logger.debug("拒答完成态记录跳过: %s", exc)


class ChatLlmMixin:
    """LLM 调用与续写行为。"""

    def _resolve_auto_effort(self, ctx: ChatContext):
        """G2 per-turn 自动定档：调用方未显式选档时，按查询难度保守推断并回写
        metadata["thinking_effort"]（与指令注入/reasoning_effort 两路共用单一真源）。

        HN3/HC4（2026-11-13）：歧义不再"什么都不留"——显式回退 standard 并
        落 thinking_effort_source 来源标记（explicit/inferred/fallback_standard）。
        standard 不注入回答模式指令（提示面与旧行为同形），仅让 reasoning_effort
        透传与读数面拿到确定档位。

        安全边界：显式档位绝不覆盖；kill-switch=NEUROVA_AUTO_EFFORT=off；
        无 LLM/IO，fail-open——任何异常不阻断对话。
        """
        try:
            from neurova.agent.effort_inference import auto_effort_enabled, resolveQueryEffort

            if not auto_effort_enabled():
                return
            current = ""
            if isinstance(ctx.metadata, dict):
                current = str(ctx.metadata.get("thinking_effort") or "").strip().lower()
            effort, source = resolveQueryEffort(ctx.user_input or "", current)
            if source == "explicit":  # 尊重调用方显式档位（含 standard），绝不改写
                return
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["thinking_effort"] = effort
            ctx.metadata["thinking_effort_source"] = source
        except Exception:  # noqa: BLE001 - 自动定档失败回落现状，不阻断对话
            logger.debug("自动定档解析失败（忽略）", exc_info=True)

    async def _resolve_task_profile(self, ctx: ChatContext):
        """R3/R6 任务级执行档位解析（§10.2，2026-11-13）。

        优先级：调用方显式 metadata.task_profile > agent 存储档位（R6，
        governance 面派发）> 任务分类器（R3，NEUROVA_TASK_PROFILE=1 灰度开）
        > 部署 env 档位（不设 ContextVar 即回落）。

        结果写 turn 级 ContextVar（`agent/turn_profile`），同轮的门控装配
        （`_buildGateRunner`）、分段提醒（budget_stages）与溢出阈值
        （tool_offload）读到同一份档位；metadata 落 task_profile/source/
        confidence 供读数。fail-open：任何异常回落部署默认，不阻断对话。
        """
        try:
            from neurova.agent.turn_profile import (
                VALID_PROFILES,
                recordProfileUsage,
                setTurnProfile,
            )

            meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}
            explicit = str(meta.get("task_profile") or "").strip().lower()
            if explicit and explicit in VALID_PROFILES:  # 调用方显式指定，绝不覆盖
                setTurnProfile(explicit)
                recordProfileUsage(explicit, "explicit")
                return
            if explicit:
                # P3-2：非法显式档位不记 usage、不短路——继续走存储档位/分类器解析
                logger.warning(
                    "忽略非法 task_profile=%r（合法域 %s），继续按存储档位/分类器解析",
                    explicit,
                    VALID_PROFILES,
                )
            from neurova.agent.agent_identity import resolveAgentId

            agent_id = resolveAgentId(self._agent)
            if agent_id:
                from neurova.security.agent_profile_settings import get_agent_profile

                stored = get_agent_profile(agent_id)
                if stored:  # R6：管理员为该 agent 派发的档位
                    setTurnProfile(stored)
                    recordProfileUsage(stored, "agent_stored")
                    return
            from neurova.agent.turn_profile import (
                classifyTaskProfile,
                taskProfileEnabled,
            )

            if not taskProfileEnabled():  # R3 分类器灰度默认关
                return
            profile, source, confidence = await classifyTaskProfile(ctx.user_input or "")
            setTurnProfile(profile)
            recordProfileUsage(profile, source)
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["task_profile"] = profile
            ctx.metadata["task_profile_source"] = source
            ctx.metadata["task_profile_confidence"] = round(float(confidence), 3)
        except Exception:  # noqa: BLE001 - 档位解析失败回落部署默认
            logger.debug("任务级档位解析失败（忽略）", exc_info=True)

    def _apply_thinking_effort(self, ctx: ChatContext):
        """按 metadata.thinking_effort（light/standard/deep）注入回答深度指令。

        采用提示词方式而非原生 reasoning 参数：对所有模型通用，
        且避免不支持的 API 因未知参数报 400。
        """
        self._resolve_auto_effort(ctx)
        effort = ""
        if isinstance(ctx.metadata, dict):
            effort = str(ctx.metadata.get("thinking_effort") or "").lower()
        directive = _thinking_directive(effort)
        if not directive:
            return
        target = None
        for msg in ctx.context:
            if isinstance(msg, dict) and msg.get("role") == "system":
                target = msg
                break
        if target is None:
            ctx.context.insert(0, {"role": "system", "content": directive})
        else:
            existing = str(target.get("content") or "")
            if "【回答模式" in existing:
                # 已有思考模式标记时原位替换，避免多轮累积
                import re

                target["content"] = re.sub(r"【回答模式[^\n]*】[^\n]*", directive, existing, count=1)
            else:
                target["content"] = f"{existing}\n\n{directive}".strip()

    async def _step_llm_call(self, ctx: ChatContext):
        """Agent Loop 调用 + 自动续写"""
        # B4：命令分发已产出回复 → 跳过 LLM（低延迟确定性路径）；
        # 读 ctx 轮次态，杜绝实例标志跨轮滞留
        if isinstance(ctx.metadata, dict) and ctx.metadata.get("command_dispatched"):
            logger.info("B4 命令分发已应答，跳过 LLM 调用")
            # A-21：命令轮提前返回也必须清理视觉路由覆盖——_flush_vision_attachments
            # 可能在本轮已激活请求级 override（ContextVar 随请求任务存活，不会
            # 因提前返回消亡），漏清会让同任务后续 LLM 调用串到视觉模型。
            self._clear_vision_routing(ctx)
            return
        # 任务2：actionability 门控判定不可行 → 跳过 LLM（结构化标记，交上层裁决）
        if isinstance(ctx.metadata, dict) and ctx.metadata.get("actionable") is False:
            logger.info(
                "actionability 门控判定不可行（origin=%s reason=%s），本轮跳过 LLM 调用",
                ctx.metadata.get("actionable_origin"),
                ctx.metadata.get("actionable_reason"),
            )
            ctx.reply = ""
            return
        # P2-10：UserPromptSubmit 钩子 block → 早退拒答（不走 LLM 不进工具链）。
        # 拒答以诚实文案出街（空回复对用户是静默吞轮）。
        if isinstance(ctx.metadata, dict) and ctx.metadata.get("user_prompt_blocked"):
            _blockReason = ctx.metadata.get("user_prompt_blocked_reason")
            logger.info("UserPromptSubmit 钩子拒绝本轮输入（reason=%s），跳过 LLM 调用", _blockReason)
            ctx.reply = f"⛔ 本轮输入被 UserPromptSubmit 钩子拒绝：{_blockReason}"
            return
        # 认知安全门（C1）enforce：输入判不安全 → 早退诚实拒答（不走 LLM、不进工具链）。
        # 拒答点名原因与回退路径，不静默吞轮（修复教义第 2 条：报错以诚实形态暴露）。
        if isinstance(ctx.metadata, dict) and ctx.metadata.get("cognitive_security_blocked"):
            _cs = ctx.metadata.get("cognitive_security") or {}
            logger.warning(
                "认知安全门 enforce 拦截本轮输入（findings=%s highest=%s）",
                _cs.get("finding_count"),
                _cs.get("highest_severity"),
            )
            ctx.reply = (
                "该消息触发了安全防护：检测到疑似提示注入或敏感信息，本轮未处理。"
                "如属误拦，可在系统设置 security 分区将 cognitive_security_mode 调回 observe。"
            )
            return
        await self._resolve_task_profile(ctx)
        self._apply_thinking_effort(ctx)
        tools_for_llm = await self.context_orchestrator.build_tools_for_llm()

        # 工具链升级 T5：本轮可见文本 = system 轮 + 最近 8 条消息内容，供日期
        # 落地校验（Needle "system facts 许可"同构：system 含注入当前日期事实）。
        # ContextVar 在同一 asyncio 任务链内对下游 _execute_single_tool 可见。
        try:
            from neurova.security.arg_grounding import set_conversation_source

            _msgs = ctx.context or []
            _lead = [_msgs[0]] if _msgs and _msgs[0].get("role") == "system" else []
            set_conversation_source("\n".join(
                str(m.get("content", "")) for m in _lead + _msgs[-8:]))
        except Exception:  # noqa: BLE001 - 防线数据注入失败不阻断对话
            pass

        # 移除已自动执行的工具
        if ctx.tool_decision == "auto_executed" and ctx.auto_execute_result and tools_for_llm:
            executed_tool = ctx.auto_execute_result.get("tool_name", "")
            original_count = len(tools_for_llm)
            tools_for_llm = [t for t in tools_for_llm if t.get("function", {}).get("name", "") != executed_tool]
            if len(tools_for_llm) < original_count:
                logger.info("已从工具列表移除已执行工具: %s", executed_tool)

        # 广播 AGENT_THINKING 事件
        try:
            from neurova.sync.session_sync_manager import EventType

            await self._sync_event(
                ctx,
                EventType.AGENT_THINKING,
                {
                    "stage": "llm_call",
                    "tools_count": len(tools_for_llm) if tools_for_llm else 0,
                },
            )
        except ImportError:
            logger.debug("EventType 导入失败，跳过事件广播")

        # P1-2：上一轮转后台的工具完成后，把结果提示注入本轮 LLM 上下文
        # G5-B：带外批准/拒绝的终态走同一条晚到通路，故在此一起排干
        try:
            _coordinator = getattr(self.tool_executor, "tool_coordinator", None)
            if _coordinator:
                for _hint in _coordinator.pop_pending_hints(ctx.session_id):
                    _outcome = (
                        str(_hint.get("result"))[:800]
                        if _hint.get("success")
                        else f"失败: {_hint.get('error')}"
                    )
                    if _hint.get("kind") == "approval":
                        # 措辞必须与后台完成区分开：这条的语义是"人工裁决之后才跑的"，
                        # 模型据此知道先前那次「待用户确认」已有下文，而不是又一件后台事。
                        ctx.context.append({
                            "role": "system",
                            "content": (
                                f"[审批已裁决] {_hint.get('tool_name')}"
                                f"（call_id={_hint.get('task_id')}）："
                                f"{'已获准执行，结果: ' if _hint.get('success') else ''}{_outcome}"
                            ),
                        })
                        continue
                    ctx.context.append({
                        "role": "system",
                        "content": (
                            f"[后台工具完成] {_hint.get('tool_name')}"
                            f"（task_id={_hint.get('task_id')}）：{_outcome}"
                        ),
                    })
        except Exception:
            logger.debug("后台工具提示注入跳过", exc_info=True)

        # S6 主动压缩：越过触发水位（预算×CONTEXT_COMPACT_TRIGGER_RATIO）即折叠。
        # 严格变小守卫失败（CompactionNotShrinkingError）不阻断本轮——主动路径
        # 宁可带着偏大的上下文走，也不因压缩器异常丢轮；溢出兜底路径才显式报错。
        # S15：失败已在 _autoCompactContextIfNeeded 内计入递增冷却后原样上抛。
        try:
            await self._autoCompactContextIfNeeded(ctx)
        except Exception:
            logger.warning("主动上下文压缩失败（不阻断本轮，已进入冷却）", exc_info=True)

        if self.loop:
            # 上下文组成实测（聊天页"上下文容量"面板数据源）：
            # 此刻 ctx.context（含 system 注入）与 tools_for_llm 均已定型、
            # 紧邻真实 LLM 请求——实测口径与发送内容一致。失败静默不影响回复。
            try:
                from neurova.context.composition import measure_composition

                _ctx_window = None
                try:
                    from neurova.llm.llm_router import resolveModelContextWindowDetail

                    _llmConfig = getattr(self.config, "llm_config", None)
                    _ctx_window, _source = resolveModelContextWindowDetail(
                        str(getattr(_llmConfig, "model", "") or ""),
                        str(getattr(self.config, "llm_provider", "")
                            or getattr(self.config, "provider_id", "")
                            or getattr(_llmConfig, "provider_id", "") or ""),
                    )
                except Exception:
                    logger.debug("usage 回退读取失败", exc_info=True)
                measure_composition(
                    agent_id=getattr(self.config, "agent_id", "default") or "default",
                    messages=ctx.context,
                    tools=tools_for_llm,
                    context_window=_ctx_window,
                    session_id=ctx.session_id,
                )
            except Exception:
                logger.debug("上下文组成实测跳过", exc_info=True)
            ctx.reply = await self._callAgentLoopWithOverflowGuard(ctx, tools_for_llm)
        else:
            ctx.reply = await self._call_legacy(ctx)

        # 判据 7（工单 §12.7 第 7 条）/ 裁决 D3：命中率以 provider `cached_tokens`
        # 计，**不用估算口径自证**。组成快照在上方 LLM 调用**之前**实测（口径与
        # 发送内容一致），而本轮真值只能调用之后拿到 —— 故在此用本轮真值回填
        # 同一份快照，而不是把上一轮的贴到本轮组成上（形状对、内容错）。
        self._backfillProviderCacheUsage(ctx)

        # 解析并执行文本中的工具调用
        ctx.reply = await self.tool_executor.execute_text_tool_calls(ctx.reply, ctx.user_input)

        # P0#5：定稿句柄解码——本轮注册过的 ref 句柄还原
        # 真实 memory_id（落库/审计/UI 消费），本轮外句柄（模型从历史回放或
        # 幻觉伪造）标记整体剥离。流式通道本轮仍为句柄原文（SSE 后缀缓冲
        # 按计划后置，报告 §7 #5）。
        try:
            if ctx.citation_registry is not None and ctx.reply:
                from neurova.memory.citation import decode_citation_handles

                self._recordKnowledgeCitations(ctx)
                ctx.reply = decode_citation_handles(ctx.reply, ctx.citation_registry)
        except Exception:  # noqa: BLE001 - 解码故障不阻断回复
            logger.debug("citation 句柄解码跳过", exc_info=True)

        # 广播工具调用结果
        tool_messages = self._collect_tool_messages()
        self._recordExplicitToolOutcome(ctx, tool_messages)
        if tool_messages and not getattr(ctx, "sync_tool_events_emitted", False):
            try:
                from neurova.sync.session_sync_manager import EventType

                # E2 隐私门控：出口脱敏（敏感键脱敏 / private 事件丢 params）
                from neurova.security.privacy_gate import redact_tool_messages_for_channel

                await self._sync_event(
                    ctx,
                    EventType.AGENT_TOOL_RESULT,
                    {
                        "tool_messages": redact_tool_messages_for_channel(tool_messages),
                    },
                )
            except ImportError:
                logger.debug("EventType 导入失败，跳过事件广播")

        # P1-1④ ack 集：本轮 LLM 请求成功 → 上次视图内 chunk 确认已读
        # （供 pool 分层剪枝：未读 TOOL_CALL 优先入视图，已读的作折叠候选）
        try:
            self.context_orchestrator.mark_last_view_seen()
        except Exception:
            logger.debug("视图已读确认跳过", exc_info=True)

        # 视觉路由覆盖恢复：LLM 主调用与工具续调均已完成，覆盖使命结束        #（异常路径不经过此处——ContextVar 随请求任务消亡，无跨轮残留）
        self._clear_vision_routing(ctx)

    def _backfillProviderCacheUsage(self, ctx: ChatContext) -> bool:
        """把本轮供应商真值回填进组成快照（判据 7 的闭环点）。

        真值出处**只有一处**：`core.usage_accounting.last_call()` —— 它已是
        `multi_model_client._extract_cache_tokens` 归一后的形状（OpenAI
        `prompt_tokens_details.cached_tokens` 与 Anthropic 风格合并到
        `cache_read_tokens`）。不在这里另解析一份供应商 usage：那是第二份归一口径。

        无真值 / 无快照 / prompt token 为 0 都如实返回 False，不改读数、不伪造
        （回填语义在 `composition.applyProviderCacheUsage` 单点定义）。
        """
        try:
            from neurova.context.composition import applyProviderCacheUsage
            from neurova.core.usage_accounting import get_usage_accounting

            return applyProviderCacheUsage(
                getattr(self.config, "agent_id", "default") or "default",
                ctx.session_id,
                get_usage_accounting().last_call(),
            )
        except Exception:  # noqa: BLE001 - 观测副路径失败不影响回复
            logger.debug("供应商命中率回填跳过", exc_info=True)
            return False

    async def _call_agent_loop(self, ctx: ChatContext, tools_for_llm: Optional[List]) -> str:
        """通过 Agent Loop 调用 LLM"""
        try:
            if ctx.stream:
                reply = await self._call_loop_stream(ctx, tools_for_llm)
            else:
                reply = await self._call_loop_normal(ctx, tools_for_llm)
            return legacy_call.raiseForLlmErrorText(reply)
        except Exception as e:
            # LLM 供应商错误（限流/认证/连接/token 超限）必须直接上抛：
            # 静默 fallback 到 legacy 会掩盖真实原因（实测缺陷：限流被转译成
            # 无关的 TypeError，用户拿到空回复）。legacy 仅供 Loop 自身实现
            # 错误时兜底。
            from neurova.llm_client import LLMError

            if isinstance(e, LLMError) or isApiConfigError(e):
                logger.error("Agent Loop LLM 供应商错误，不 fallback: %s", e)
                raise
            # Loop 实现错误 fallback 到 legacy（记录原因，禁止静默）
            logger.warning("Agent Loop failed (%s: %s), falling back to legacy", type(e).__name__, e)
            return legacy_call.raiseForLlmErrorText(await self._call_legacy(ctx))

    async def _call_loop_normal(self, ctx: ChatContext, tools_for_llm: Optional[List]) -> str:
        """非流式调用 Agent Loop（含自动续写）"""
        response = await self.loop.predict_step(
            messages=ctx.context, tools=tools_for_llm, stream=False,
            thinking_effort=self._effort_of(ctx),
            thinking_enabled=self._thinking_flag_of(ctx),
            thinking_budget=self._thinking_budget_of(ctx),
        )
        reply = response.content if response else ""
        legacy_call.raiseForLlmErrorText(reply)

        # 捕获思考过程
        if response and hasattr(response, "reasoning_content") and response.reasoning_content:
            self._agent.set_current_reasoning(response.reasoning_content)

        # 非流式对等"输出预算耗尽"恢复（对齐流式 openai_loop._predict_stream）：
        # 思考模型把 max_tokens 吃满 → finish_reason=length 但正文为空，HTTP 200
        # 无异常、_auto_continue 因空正文护栏直接放弃 → 渠道收到空气泡/截断。
        # 关思考 + 放宽输出预算单次重试；重试仍空则交回原逻辑（不二次重试防循环）。
        if (
            response
            and _is_length_truncated(getattr(response, "finish_reason", ""))
            and not (reply or "").strip()
            and not getattr(response, "tool_calls", None)
        ):
            # 与环侧共用同一份判据与文案（教义第 6 条）：本轮思考是**退化**而非"太长"，
            # 而"关思考/降档"在这台网关上发不出去 ⇒ 重试与自动续写都只是再等一次连发
            # （实测：非流式同形重试在 6 分钟后撞出第二段同样的连发，整轮仍无正文）。
            from neurova.agent.loops.reasoning_degeneracy import (
                FUTILE_THINKING_RETRY_NOTICE,
                stripDegeneracy,
            )
            from neurova.llm.provider_compat import thinkingKnobReachesGateway

            _degenerated = stripDegeneracy(
                getattr(response, "reasoning_content", None) or ""
            )[1] is not None
            if _degenerated and not thinkingKnobReachesGateway(self.llm_client, {}):
                logger.warning(
                    "[CTX_RECOVERY] 非流式思考退化且该网关收不到关思考的键，"
                    "跳过原地重试与自动续写（这一轮没有可续的正文）"
                )
                return FUTILE_THINKING_RETRY_NOTICE
            try:
                from neurova.agent.loops.openai_loop import _raised_output_budget
                from neurova.llm.model_limits import resolve_config_output_budget

                llm_config = getattr(self.llm_client, "config", None)
                cur_budget = resolve_config_output_budget(
                    llm_config,
                    str(getattr(self.llm_client, "provider_id", "") or ""),
                )
                logger.warning("[CTX_RECOVERY] 非流式输出预算耗尽(length)且正文为空，关思考+放宽预算单次重试")
                retry = await self.loop.predict_step(
                    messages=ctx.context, tools=tools_for_llm, stream=False,
                    thinking_enabled=False, max_tokens=_raised_output_budget(cur_budget),
                )
                if retry and (getattr(retry, "content", "") or "").strip():
                    response = retry
                    reply = retry.content
            except Exception:
                logger.debug("非流式 length 重试跳过", exc_info=True)

        # 自动续写
        reply = await self._auto_continue(ctx, response, reply, tools_for_llm)

        return reply

    def _effort_of(self, ctx: "ChatContext") -> str:
        """取本轮思考档位（light/standard/deep），无 metadata 或未设置时空串。"""
        if isinstance(ctx.metadata, dict):
            return str(ctx.metadata.get("thinking_effort") or "").strip().lower()
        return ""

    def _thinking_flag_of(self, ctx: "ChatContext"):
        """B1-3：本轮思考开关（None=未设置，True/False=显式开关）。"""
        if isinstance(ctx.metadata, dict) and "thinking_enabled" in ctx.metadata:
            value = ctx.metadata.get("thinking_enabled")
            return None if value is None else bool(value)
        return None

    def _thinking_budget_of(self, ctx: "ChatContext"):
        """B1-3：本轮思考 token 预算（None=未设置）。"""
        if isinstance(ctx.metadata, dict):
            value = ctx.metadata.get("thinking_budget")
            if value:
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return None
        return None

    async def _auto_continue(self, ctx: ChatContext, response, reply: str, tools_for_llm: Optional[List]) -> str:
        """截断自动续写（实现见 `agent/continuation_rounds.py`，此处只留接口）。"""
        return await continuation_rounds.runContinuationRounds(self, ctx, response, reply, tools_for_llm)

    async def _call_legacy(self, ctx: ChatContext) -> str:
        """传统 fallback — 直接通过 llm_client 调用 LLM

        注意: 此方法仅在 Agent Loop 不可用时使用。
        历史更新和记忆保存由 _step_post_processing() 统一处理，
        此处不再重复。
        """
        if ctx.stream:
            return await self._call_legacy_stream(ctx)
        else:
            return await self._call_legacy_normal(ctx)

    async def _call_legacy_normal(self, ctx: ChatContext) -> str:
        """非流式 fallback（实现见 `agent/legacy_call.py`，此处只留接口）。"""
        return await legacy_call.callLegacyNormal(self, ctx)

    async def _call_legacy_stream(self, ctx: ChatContext) -> str:
        """流式 fallback

        读取循环本体在 `legacy_stream_turn`（本文件是每轮对话的必经面，性能门禁对它
        设了尺寸上限）；这里只做装配：产流、错误分类口径、citation 缓冲。
        """
        from neurova.agent.legacy_stream_turn import consumeLegacyStream
        from neurova.agent.loops.base import BaseAgentLoop

        return await consumeLegacyStream(
            self.llm_client.chat_stream(ctx.context),
            eventEmitter=ctx.event_emitter,
            metadata=ctx.metadata,
            # ④ 流式 citation 缓冲（同 _call_loop_stream：仅本轮有句柄才启用）
            citationRegistry=ctx.citation_registry,
            # 错误分类口径单源在 BaseAgentLoop（testPipelineHoldsNoSecondClassifier）：
            # 缺了它 legacy 路退回裸 RuntimeError，404 模型级分类失效 → 供应商
            # 守卫认不出 → 错误地二次 fallback 撞同一个坏模型（"回复时有时无"）。
            buildLLMError=BaseAgentLoop._raise_for_error_dict,
        )
