# -*- coding: utf-8 -*-
"""ChatPipeline 最终落盘、轨迹、PostChat 与结果组装。"""
import asyncio
from typing import Any, Dict, List

from neurova.agent.chat_context import ChatContext
from neurova.core.logger import get_logger
from neurova.core.tenant_scope import resolve_tenant

logger = get_logger(__name__)


class ChatFinalizationMixin:
    """回复定稿与后处理行为。"""

    async def _auto_checkpoint(self, ctx: ChatContext):
        """P1-5 自动检查点：会话完整状态 → git 裸仓库（auto ref，防抖内建）。

        service 惰性建（agent_id 维度）并缓存到 agent。快照内容 =
        session_manager 的完整消息历史（get_history，与回合末落盘同一事实源）
        叠加本轮回执四字段——此前只存四字段的"缩水快照"撑不起恢复面。
        kb_files 不传：知识库文件快照等知识库子系统提供注入口后再接
        （service 参数保留给该未来接点，此处不传空字典装作已接线）。
        任何异常只 debug 日志，绝不阻断主对话流程。
        """
        try:
            if not getattr(self._agent, "checkpoints_enabled", True):
                return
            from neurova.checkpoints.service import CheckpointService

            service = getattr(self._agent, "_checkpoint_service", None)
            if service is None:
                service = CheckpointService(agent_id=self.config.agent_id)
                self._agent._checkpoint_service = service

            session_key = ctx.session_id or "default"
            messages: list = []
            session_manager = self.session_manager
            if session_manager is not None:
                messages = session_manager.get_history(
                    self.config.agent_id, session_key
                )
            session_data = {
                "user_input": ctx.user_input,
                "reply": ctx.reply,
                "trace_id": ctx.trace_id,
                "turn": getattr(self._agent, "turn_count", 0),
                "messages": messages or [],
            }
            service.snapshot_auto(session_key, session_data)
        except Exception as e:
            logger.debug("自动检查点跳过: %s", e)

    def _applyAnswerFactGuard(self, ctx: "ChatContext") -> None:
        """W5 生成后事实回查（specs/2026-10-30 §6）：只标记，不改写原句。

        shadow 只把报告写进本轮 metadata（消息零变化）；on 才在消息末尾追加一行
        核验注记，且只列"未在证据中核到"的声明。守卫自身任何失败都让路。
        """
        if not ctx.reply:
            return
        try:
            from neurova.knowledge.guards.answer_fact_guard import (
                guardMode,
                renderGuardNote,
                runAnswerFactGuard,
            )

            mode = guardMode()
            if mode == "off":
                return
            from neurova.knowledge.foundation.knowledge_facts import (
                get_knowledge_fact_store,
            )

            report = runAnswerFactGuard(
                ctx.reply,
                ctx.relevant_memories or [],
                get_knowledge_fact_store(),
                self._factDomain(),
                resolve_tenant(ctx.metadata),
            )
        except Exception as exc:  # noqa: BLE001 - 守卫失败绝不影响回复
            logger.debug("事实回查跳过: %s", exc)
            return
        if report is None:
            return
        if isinstance(ctx.metadata, dict):
            ctx.metadata["answer_fact_guard"] = report.toMetadata()
        if mode == "on" and report.contradicted:
            ctx.reply = f"{ctx.reply}\n\n{renderGuardNote(report)}"

    async def _step_post_processing(self, ctx: ChatContext):
        """对话历史更新、轨迹记录、PostChatPipeline"""
        if not ctx.caller_provided_history:
            # P1-10: 围栏凭证随行——claim 已被夺权时此处写入会被拒绝
            self.memory_agent.update_history(
                ctx.user_input, ctx.reply, writer_claim=ctx.writer_claim, session_id=ctx.session_id
            )

        # P1-5：会话自动快照（检查点子系统，防抖内建；异常吞掉不阻断主流程）
        await self._auto_checkpoint(ctx)

        # 记录 LLM 调用事件
        if self._trajectory_recorder and ctx.trace_id:
            # P3-12 接线：response_id 取自 usage 记账的本次调用真值（provider 响应/分片 id），
            # 供轨迹与供应商侧日志对账；读取失败不影响回复。
            _last_llm: Dict[str, Any] = {}
            try:
                from neurova.core.usage_accounting import get_usage_accounting

                _last_llm = get_usage_accounting().last_call() or {}
            except Exception:  # noqa: BLE001 - 观测副路径失败不影响回复
                logger.debug("llm_call_end response_id 读取跳过", exc_info=True)
            self._trajectory_recorder.record_event(
                trace_id=ctx.trace_id,
                event_type="llm_call_end",
                data={
                    "reply_length": len(ctx.reply) if ctx.reply else 0,
                    "model": self.config.llm_config.model,
                    "response_id": _last_llm.get("response_id"),
                },
            )

        # G2 判定结果写回历史：verdict 摘要并入同一条 reasoning trace，
        # 使反思链能吃到"是否真完成"这个事实（§4.5 的第 3 个消费者）。
        # 无目标或未判定时不写，不留空条目。
        try:
            from neurova.core.turn_context import get_turn_goal, get_turn_goal_verdict

            _goal = get_turn_goal()
            _verdict = get_turn_goal_verdict()
            if _goal and _verdict and ctx.reasoning_trace_id and self.trace_manager:
                _outcome = (
                    "达成" if _verdict.get("achieved")
                    else ("判据不可用" if not _verdict.get("parse_ok") else "未达成")
                )
                self.trace_manager.add_step(
                    ctx.reasoning_trace_id,
                    action="goal_verification",
                    input_summary=str(_goal.get("statement") or "")[:200],
                    output_summary=(
                        f"{_outcome}；缺失：{'；'.join(_verdict.get('missing') or []) or '无'}"
                    )[:200],
                )
        except Exception as e:  # noqa: BLE001 - 判定写回失败不影响主流程
            logger.debug("目标判定写回推理链失败: %s", e)

        from neurova.agent.agent_identity import resolveAgentId as _resolveAgentId

        # 推理链记录
        if ctx.reasoning_trace_id and self.trace_manager:
            try:
                # P2 剩余清单：优先真实 usage（usage_accounting.last_call，multi_model_client
                # 已入账）；无真实值时回退字符长度估算（向后兼容）
                # 回退估算（优先真实 usage——下方若取到入账则覆盖此值）
                total_tokens = len(ctx.user_input) + len(ctx.reply) if ctx.reply else len(ctx.user_input)
                try:
                    from neurova.core.usage_accounting import get_usage_accounting

                    last = get_usage_accounting().last_call()
                    if last and last.get("total_tokens"):
                        total_tokens = last["total_tokens"]
                except Exception as usage_err:
                    logger.debug("usage 快照读取失败，回退字符估算: %s", usage_err)
                self.trace_manager.finish_trace(ctx.reasoning_trace_id, ctx.reply or "", total_tokens=total_tokens)
            except Exception as e:
                logger.warning("推理链记录失败: %s", e)

        # 结晶器观察：由 post_chat Step9 → on_experience_recorded 统一驱动
        # （真实成败信号、agent 级隔离、纯对话轮也观察）。此处原有一个依赖
        # agent._last_tool_used 的直挂分支——该属性全仓只读不写（生产永不
        # 触发的死代码），且硬编码 success=True 会污染结晶缓冲，故删除。

        # PostChatPipeline - 优先使用 PipelineExecutor
        # Bug #5+11: 提取 _run_post_chat_pipeline 辅助方法，消除 fallback 代码重复
        # Bug #5: 检查 post_chat_pipeline 是否为 None，避免 AttributeError
        post_result = await self._run_post_chat_pipeline(ctx)

        # 组装结果
        ctx.result = {
            "text": ctx.reply,
            "audio_path": post_result.get("audio_path"),
            "audio_data": post_result.get("audio_data"),
            "cognitive_score": post_result.get("cognitive_score"),
            "experience_used": len(ctx.experience_items) > 0,
            "experience_count": len(ctx.experience_items),
            "session_id": post_result.get("actual_session_id"),
            "reasoning": self._agent.current_reasoning,
            "tool_messages": self._collect_tool_messages(),
            "proactive_question": post_result.get("proactive_question"),
            # RSI 摘要（真接线）：不是整个迭代 dict，而是
            # {status, applied_count, gain, phase_advanced, turn, stale}——
            # 字段名对齐 RSIOrchestrator.run_iteration 真实输出，由
            # neurova.evolution.rsi.result_summary 裁剪。RSI 步骤已后台化，
            # 这里给的是该会话最近一次已完成迭代（从未跑过则 None）。
            "rsi": post_result.get("rsi"),
        }

        # 结束轨迹。事件 data 必须可 JSON 序列化：`audio_data` 是 TTS 原始 bytes，
        # 原样塞进 output_end 会让整条轨迹 json.dumps 失败（每轮必现
        # "Object of type bytes is not JSON serializable"）。轨迹只留字节数，
        # 不承载音频本体。
        traceResult = {k: v for k, v in ctx.result.items() if k != "audio_data"}
        audioData = ctx.result.get("audio_data")
        if audioData is not None:
            traceResult["audio_bytes"] = (
                len(audioData) if isinstance(audioData, (bytes, bytearray)) else 0
            )
        if self._trajectory_recorder and ctx.trace_id:
            self._trajectory_recorder.record_event(
                trace_id=ctx.trace_id,
                event_type="output_end",
                data={"result": traceResult},
            )
            self._trajectory_recorder.end_trace(ctx.trace_id)

        # HN4/HC4：Stop 会话钩子（hooks_engine 的 Stop 事件此前已定义、全仓
        # 零调用点）。默认关（NEUROVA_STOP_HOOKS=1 灰度开）；fail-open，
        # 钩子故障不影响本轮结果交付。
        # P3-4：runStopHooks 内部是 subprocess.run 同步等待（最长 600s），
        # 放线程池执行——不阻塞事件循环。
        try:
            from neurova.core.hooks_engine import runStopHooks

            await asyncio.to_thread(
                runStopHooks,
                {
                    "event": "Stop",
                    "session_id": ctx.session_id,
                    "agent_id": _resolveAgentId(self._agent),
                    "user_input": str(ctx.user_input or "")[:2000],
                    "reply": str(ctx.reply or "")[:2000],
                },
            )
        except Exception as e:  # noqa: BLE001 - 钩子故障不阻断结果交付
            logger.debug("Stop 钩子执行失败(忽略): %s", e)

    async def _run_post_chat_pipeline(self, ctx: ChatContext) -> Dict[str, Any]:
        """执行对话后处理管线（委托 PostChatPipeline.process）。

        Bug #5: 检查 post_chat_pipeline 是否为 None，避免 AttributeError。
        """
        if self.post_chat_pipeline is None:
            raise RuntimeError(
                "post_chat_pipeline is not initialized — cannot execute post-chat processing."
            )

        # 落点责任已归后处理：此后若再抛（如 TTS/反思等旁路步骤炸），失败落点
        # 不得补第二条 assistant——同轮两条回复会长出重复气泡。
        ctx.post_chat_ran = True

        return await self.post_chat_pipeline.process(
            user_input=ctx.user_input,
            reply=ctx.reply,
            session_id=ctx.session_id,
            save_memory=ctx.save_memory,
            enable_tts=ctx.enable_tts,
            metadata=ctx.metadata,
            writer_claim=ctx.writer_claim,
            user_already_persisted=ctx.user_message_persisted,
        )

    def _collect_tool_messages(self) -> List[Dict]:
        """收集工具调用消息"""
        return self._agent.get_tool_messages_snapshot()
