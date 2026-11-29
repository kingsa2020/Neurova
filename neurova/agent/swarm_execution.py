# -*- coding: utf-8 -*-
"""蜂群 SwarmExecutionMixin 领域实现。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.swarm_support import SUBAGENT_ACTIVE_STATUSES, SUBAGENT_COMPLETED, SUBAGENT_FAILED, SUBAGENT_RUNNING, SubAgentRun, transitionRun
from neurova.core.agent_run_ledger import SUBAGENT_CAUSE_CANCELLED, SUBAGENT_CAUSE_TIMEOUT
from neurova.agent.task_unit import renderTaskUnitPrompt
from neurova.agent.acceptance_gate import runAcceptanceLoop
from neurova.agent.review_gate import runReviewLoop
from neurova.agent.swarm_runtime import (
    EVENT_ERROR_SUMMARY_CHARS,
    STALL_FIRST_REMINDER_DEFAULT_S,
    STALL_FIRST_REMINDER_ENV,
    STALL_REMINDER_CAP_DEFAULT_S,
    STALL_REMINDER_CAP_ENV,
    SUBAGENT_BUDGET_ENV,
    StreamEmitter,
    _runQueue,
    memberChatScope,
    resetCurrentSubagentId,
    reset_subagent_depth,
    setCurrentSubagentId,
    set_subagent_depth,
)

logger = logging.getLogger(__name__)


class SwarmExecutionMixin:
    """SwarmExecutionMixin：状态仅来自 SwarmManager 实例。"""

    async def _execute(
        self,
        run: SubAgentRun,
        agent: Any,
        initiator_agent: Optional[Any],
        stream: bool,
    ) -> None:
        """执行子 Agent：无论成功/失败，finally 释放其预留的模型并发槽（防泄漏）。"""
        # 卡死看门狗（发现而不裁决）：随 run 存活，终态即撤
        watchdog = asyncio.create_task(self._stallWatchdog(run))
        try:
            await self._run_member(
                run,
                agent,
                initiator_agent,
                stream,
                subagentType=run.subagent_type,
                toolAllowlist=run.tool_allowlist,
            )
        finally:
            watchdog.cancel()
            self._release_slot(run)
            # P1-4：终态结算——放行依赖已满足的 blocked 任务 / 判失败依赖未验收的下游
            self._settleDependencies(run)

    def _stallFirstSeconds(self) -> float:
        """卡死首报阈值（秒）；0 = 看门狗关闭。env 现取，默认 900s。"""
        raw = (os.environ.get(STALL_FIRST_REMINDER_ENV) or "").strip()
        try:
            return float(raw) if raw else STALL_FIRST_REMINDER_DEFAULT_S
        except ValueError:
            return STALL_FIRST_REMINDER_DEFAULT_S

    def _stallCapSeconds(self) -> float:
        """续报间隔的指数退避上限（秒），默认 4h。"""
        raw = (os.environ.get(STALL_REMINDER_CAP_ENV) or "").strip()
        try:
            return float(raw) if raw else STALL_REMINDER_CAP_DEFAULT_S
        except ValueError:
            return STALL_REMINDER_CAP_DEFAULT_S

    async def _stallWatchdog(self, run: SubAgentRun) -> None:
        """P2（蜂群对照 #5）：member 无产出渐进提醒。

        进度信号 = 流式 chunk 到达（emitter 触碰 last_progress_at）＋ run 启动。
        连续无产出达首报阈值即广播 subagent_stalled + 父会话邮箱提醒，
        此后阈值指数退避（15m→30m→60m…封顶 cap）。**只提醒不裁决**：
        等/停由主代理决定；run 状态机不受影响。
        """
        first = self._stallFirstSeconds()
        if first <= 0 or not run.session_id:
            return
        cap = max(first, self._stallCapSeconds())
        poll = max(1.0, min(30.0, first / 4))
        threshold = first
        while run.status in SUBAGENT_ACTIVE_STATUSES:
            await asyncio.sleep(poll)
            if run.status not in SUBAGENT_ACTIVE_STATUSES:
                return
            stalledFor = time.monotonic() - run.last_progress_at
            if stalledFor < threshold:
                continue
            run.stall_reminder_count += 1
            payload = {
                "subagent_id": run.subagent_id,
                "agent_name": run.agent_name,
                "stalled_seconds": int(stalledFor),
                "reminder_count": run.stall_reminder_count,
                "next_threshold_seconds": int(min(threshold * 2, cap)),
                "hint": "子代理长时间无产出；可继续等待（会再提醒）或派生替代任务",
            }
            await self._broadcast(run, "subagent_stalled", payload)
            self._notifyStallMail(run, payload)
            self._logRunEvent(run, "stalled", {
                "stalled_seconds": payload["stalled_seconds"],
                "reminder_count": payload["reminder_count"],
            })
            threshold = min(threshold * 2, cap)

    def _notifyStallMail(self, run: SubAgentRun, payload: Dict[str, Any]) -> None:
        """卡死提醒投父会话邮箱（与终态回灌同通道；失败不影响主流程）"""
        self.pushParentMail(run, "子Agent卡顿", {
            "kind": "subagent_stalled",
            "subagent_id": run.subagent_id,
            "agent_id": run.agent_id,
            "task": run.task,
            "stalled_seconds": payload["stalled_seconds"],
            "reminder_count": payload["reminder_count"],
            "member_session_id": run.member_session_id,
        })

    @staticmethod
    def _traceEnabled() -> bool:
        """span 轨迹开关（kill-switch）：NEUROVA_SWARM_TRACE=off 关闭，默认开。"""
        return (os.environ.get("NEUROVA_SWARM_TRACE") or "on").strip().lower() != "off"

    def _startMemberTrace(self, run: SubAgentRun, userId: str) -> tuple:
        """开 member 轨迹与主 span，返回 (recorder, spanId)；关闭/故障返回 (None, None)。

        trace_id 落 run.trace_id（台账行经 agent_runs.trace_id 关联）；span 挂到
        轨迹根 span 成树；started 事件随 span 落轨迹。OTel bridge 在位时这些
        span/事件经既有 observer 投影到 OTel（不另接第二条导出通路）。
        """
        if not self._traceEnabled():
            return None, None
        try:
            from neurova.core.trace_recorder import get_trajectory_recorder

            recorder = get_trajectory_recorder()
            run.trace_id = recorder.start_trace(
                session_id=run.member_session_id,
                agent_id=run.agent_id,
                user_id=userId,
                metadata={
                    "kind": "swarm_member",
                    "subagent_id": run.subagent_id,
                    "parent_trace_id": run.parent_trace_id,
                    "parent_session_id": run.session_id or "",
                    "task": (run.task or "")[:200],
                    "depth": run.depth,
                },
            )
            if not run.trace_id:
                return None, None
            spanId = recorder.start_span(
                run.trace_id, "swarm_member_run", "swarm",
                parent_span_id=recorder.activeRootSpanId(run.trace_id),
            )
            recorder.record_event(
                run.trace_id, "info",
                {
                    "event": "subagent_started",
                    "subagent_id": run.subagent_id,
                    "agent_id": run.agent_id,
                    "model": run.model,
                    "origin": run.origin,
                    "depth": run.depth,
                },
                span_id=spanId,
            )
            return recorder, spanId
        except Exception as e:  # noqa: BLE001 - 轨迹故障不阻断子任务
            logger.debug("Swarm: member 轨迹开启失败（不阻断）: %s", e)
            return None, None

    def _endMemberTrace(self, recorder: Any, spanId: Optional[str], run: SubAgentRun) -> None:
        """收 span/轨迹：终态事件 + span 状态按 run 终态落，轨迹自动存档可查询。"""
        if recorder is None or not run.trace_id:
            return
        try:
            ok = run.status == SUBAGENT_COMPLETED
            if spanId:
                recorder.end_span(
                    spanId,
                    status="completed" if ok else "failed",
                    error_message=run.error or run.cause or None,
                )
            recorder.record_event(
                run.trace_id, "info",
                {
                    "event": "subagent_terminal",
                    "subagent_id": run.subagent_id,
                    "status": run.status,
                    "cause": run.cause,
                    "duration_ms": round(run.duration * 1000, 3),
                },
            )
            recorder.end_trace(run.trace_id)
        except Exception as e:  # noqa: BLE001 - 轨迹收尾故障不阻断子任务
            logger.debug("Swarm: member 轨迹收尾失败（不阻断）: %s", e)

    @staticmethod
    def _subagentAccountingUserId(initiator_agent: Any) -> str:
        """子代理记账身份：**agent 属主优先**（§3 裁定——运行台账行 user_id
        与续跑权威按属主，可见性同口径）；属主缺省才退发送者直读转发，再退
        空串。旧形发送者优先会在 admin/他人代跑时把台账行记到点击者名下，
        属主反而看不见自己的 run（台账自家注释：跟着点击者走＝接线顺手造
        出来的越权面）。fullrepo 审计 2026-11-18 B2/G3 收口。
        """
        return str(getattr(initiator_agent, "owner_user_id", "")
                   or getattr(initiator_agent, "current_user_id", "") or "")

    @staticmethod
    def _bindMemberCostContext(agentId: str, memberSessionId: str, traceId: str) -> dict:
        """member 成本上下文绑定：把 cost_tracking 的调用上下文覆写为 member
        归属（agent_id=member），返回**前值**供 finally 还原——member 结束后
        父代同任务内的后续 LLM 调用不被误记到 member 名下。读取侧见
        multi_model_client._usageAgentId（fullrepo 审计 2026-11-18 C1 收尾）。
        """
        from neurova.models.cost_tracking import get_llm_cost_context, set_llm_cost_context

        prev = get_llm_cost_context()
        set_llm_cost_context(agent_id=agentId, session_id=memberSessionId, turn_id=traceId)
        return prev

    @staticmethod
    def _restoreCostContext(prev: dict) -> None:
        """按 `_bindMemberCostContext` 返回的前值还原成本上下文。"""
        from neurova.models.cost_tracking import set_llm_cost_context

        set_llm_cost_context(
            agent_id=prev.get("agent_id"),
            session_id=prev.get("session_id"),
            turn_id=prev.get("turn_id"),
        )

    async def _run_member(
        self,
        run: SubAgentRun,
        agent: Any,
        initiator_agent: Optional[Any],
        stream: bool,
        subagentType: str = "general",
        toolAllowlist: Optional[frozenset] = None,
    ) -> None:
        """执行子 Agent 任务：广播 STARTED → chat（可流式）→ 广播 COMPLETED → 池归档"""
        transitionRun(run, SUBAGENT_RUNNING, cause="member_started")
        # B4：开跑即出队（队列只持排队中的 run；软出队，不在队不抛）
        _runQueue().dequeue(run.subagent_id)
        # P3-2（评测报告 G-12）：member 轨迹 trace——spawn→member→回流共一条可查询
        # 的 span 树；fail-open（轨迹故障/开关关闭不阻断子任务，与台账同口径）。
        userId = self._subagentAccountingUserId(initiator_agent)
        # C1 收尾：member 的 LLM 用量归因到 member agent（覆写父轮上下文，
        # finally 按前值还原）——读取侧 multi_model_client._usageAgentId。
        prevCostCtx = self._bindMemberCostContext(
            run.agent_id, run.member_session_id, run.trace_id)
        recorder, memberSpanId = self._startMemberTrace(run, userId)
        # 台账记账（§6-78 L 条）：写侧仍只在 `agent_run_ledger` 那一处，这里只调用。
        from neurova.core.agent_run_ledger import closeSubagentRun, openSubagentRun

        ledgerRunId = openSubagentRun(
            memberSessionId=run.member_session_id,
            subagentId=run.subagent_id,
            parentSessionId=run.session_id or "",
            userId=userId,
            agentId=run.agent_id,
            task=run.task,
            traceId=run.trace_id,
            projectId=run.project_id,
            teamId=run.team_id,
            # F5：spawn 时刻单源——吃 run.tenant_id，运行中不再重读租户
            tenantId=run.tenant_id,
        )
        # F5：谱系现算一次，subagent_started 载荷与 spawn_metadata 共用
        runLineage = self._runLineage(run)
        # H-4：started 事件入账（因果链接在 spawned 之后）
        self._logRunEvent(run, "started", {
            "status": run.status, "model": run.model, "trace_id": run.trace_id,
        })
        # B1/B2：外部编码代理成员（NeuacpMemberAdapter）在 chat 前绑定运行上下文
        # ——permission 桥接审批链、tool_call 镜像进账本与 span 轨迹都以此为锚。
        # 内置 Agent 无此方法，getattr 鸭子判定，零影响。
        bindRun = getattr(agent, "bindRun", None)
        if callable(bindRun):
            try:
                bindRun(run, self._logRunEvent, recorder=recorder, spanId=memberSpanId)
            except Exception as e:  # noqa: BLE001 - 绑定失败不阻断派生（外部成员按未绑定态 fail-closed）
                logger.warning("Swarm: 外部成员 bindRun 失败 (%s): %s", run.subagent_id, e)
        await self._broadcast(
            run,
            "subagent_started",
            {
                "subagent_id": run.subagent_id,
                "agent_id": run.agent_id,
                "agent_name": run.agent_name,
                "task": run.task,
                # 事件必须带事实：改前载荷没有 status，前端只能自己写死 'running'——
                # 那一刻后端确实是 running，但竞态/重放时前端无从校准，只能猜。
                "status": run.status,
                "origin": run.origin,
                "depth": run.depth,
                "subagent_type": run.subagent_type,
                "node_id": run.node_id,
                "execution_id": run.execution_id,
                "trace_id": run.trace_id,
                "parent_trace_id": run.parent_trace_id,
                # S10：团队溯源标（前端 SubAgentPanel 团队徽标）
                "team_id": run.team_id,
                "team_role": run.team_role,
                # F5：租户与谱系随事件透出（前端可选消费，不强制适配）
                "tenant_id": run.tenant_id,
                "parent_subagent_id": run.parent_subagent_id,
                "agent_path": runLineage["agent_path"],
            },
        )

        # P2（工具清单 3.1-3 续）：失败交接的原料——content chunk 同步累积，
        # 失败/取消路径取尾部作部分报告（父代不再只拿到一句 error）。
        contentBuffer: List[str] = []
        emitter: Optional[StreamEmitter] = None
        if stream:
            emitter = self._make_emitter(run, contentBuffer)

        # 深度绑定：本条链的 member 在执行期读到 run.depth。member 内的
        # `spawn_subagent` 因此算出的 child_depth = run.depth + 1——深度沿链传递，
        # 与"同时有几个兄弟在跑"无关（切片 D：深度不是广度的副作用）。
        # 绑定必须在 `await agent.chat` 之前；`finally` 复位，避免污染同任务后续链。
        depth_token = set_subagent_depth(run.depth)
        # F5 谱系：把本 run 的 id 绑进上下文——member 内 spawn_subagent 递归
        # 派生时，子代 spawn 路径据此读出 parent_subagent_id（父链单源）。
        subagentIdToken = setCurrentSubagentId(run.subagent_id)
        # P1：绑定子代理工具面白名单（执行咽喉据此结构化拦截面外工具）
        from neurova.core.turn_context import set_subagent_tool_allowlist

        set_subagent_tool_allowlist(run.tool_allowlist)
        try:
            # [签名约束] Agent.chat(user_input, *, stream, save_memory, session_id,
            # metadata, enable_tts) —— 不接受 temperature/max_tokens，
            # 子 Agent 使用自身 llm_config（独立模型/人设是蜂群的前提）。
            # event_emitter 经 metadata 透传（chat_pipeline._init_agent_state 提取）
            # P2-9：session_id = member
            # 会话键——任务对话经既有 save_to_session 落盘到
            # sessions/<agent_id>/session_<member_session_id>_*.json，member
            # 拥有可查询/可审计/跨轮恢复的普通会话，完全复用单 agent 会话
            # 存储；不再用 None（不落盘、无历史）。member 内递归 spawn 时
            # 其 current_session_id 即 member 键，治理阀门天然覆盖递归。
            spawn_metadata = {
                "source": "swarm",
                "origin": run.origin,
                "subagent_id": run.subagent_id,
                "session_id": run.member_session_id,
                # F5：帧谱系——执行体经 ctx.metadata 取用作帧账本 lineage
                "lineage": runLineage,
            }
            # S9 共享黑板：run 关联协作房间时，member 轮记忆按 room:<room_id> 作用域
            # 打标/召回（写读两侧经 memory_scope 的显式 chat_scope 透传，同构继承
            # room 语义——群群隔离、读单聊基线），不新造作用域体系。
            scopeTag = memberChatScope(run)
            if scopeTag:
                spawn_metadata["chat_scope"] = scopeTag
            if emitter is not None:
                spawn_metadata["event_emitter"] = emitter
            # stream=True（2026-09-10 蜂群超时排查）：非流式的读超时是"整段
            # 生成总窗口"，思考型子 agent 生成整份报告超窗即 ReadTimeout；
            # 流式按字节间隙计且静默看门狗/小窗实时流（SUBAGENT_CHUNK）全部依赖它
            #
            # K 条根修：流式把"整段总窗口"交给了调用方，而 `multi_model_client` 的
            # 静默看门狗**只留 WARNING 不中止**——上游停滞死流时这条 run 永久停在
            # running，既逐不出去也永远占着派生槽。故在此加一条与工具层同源的总闸。
            # S10/S11：发起人显式给的 run 级预算（runtime_budget_sec>0）优先于默认读数。
            budget = run.runtime_budget_sec if run.runtime_budget_sec > 0 else self._effectiveRuntimeBudget()
            # P1-1：member 实际收到的是"原始任务描述 + 结构化任务书"拼装提示词；
            # 台账/事件里的 run.task 保持原始文本不混排。
            memberPrompt = renderTaskUnitPrompt(run.task, run.task_unit)

            # 任务驱动回忆（14 号设计稿落地批）：派活时按任务书关键词召回
            # 经验/教训/技能/偏好注入任务提示词（proactive_recall.enabled
            # 总开关；fail-soft，不阻断派活主链）。
            try:
                from neurova.cognitive_layers.memory_layer.proactive_recall import (
                    renderTaskRecallSection,
                    taskDrivenRecall,
                )

                taskRecall = taskDrivenRecall(
                    getattr(agent, "memory_manager", None), str(run.task or ""), limitPerCategory=3
                )
                recallSection = renderTaskRecallSection(taskRecall)
                if recallSection:
                    memberPrompt = f"{memberPrompt}\n\n{recallSection}"
            except Exception as recallError:  # noqa: BLE001 — 召回失败按原任务书派活
                logger.debug("任务驱动回忆跳过: %s", recallError)

            async def doMemberChat(text: str) -> str:
                """一次 member 管线调用（流式/会话/预算与首跑同源），返回提取后正文。"""
                try:
                    response = await asyncio.wait_for(
                        agent.chat(
                            text,
                            stream=True,
                            session_id=run.member_session_id,
                            metadata=spawn_metadata,
                        ),
                        timeout=budget,
                    )
                except asyncio.TimeoutError:
                    run.cause = SUBAGENT_CAUSE_TIMEOUT
                    raise RuntimeError(
                        f"subagent_timeout（运行窗口 {budget:g}s 内未返回，已放弃这条子任务；"
                        f"尺度来自工具层 spawn_subagent 超时，可用 {SUBAGENT_BUDGET_ENV} 调整）"
                    ) from None
                textOut = self._extract_text(response)
                # P3：非流式遗留路径 LLM 失败不抛异常而是返回 "[LLM Error] ..." 文本
                # ——不得当正常报告标 completed（流式路径失败走异常分支天然 failed）
                if textOut.startswith("[LLM Error]"):
                    raise RuntimeError(textOut)
                return textOut

            report = await doMemberChat(memberPrompt)
            # S4 结果候选制：member 结果回传**先落候选**（submitted），不直接定案；
            # 验收/评审通过后由主侧经审批链 + CAS 合入，冲突保留升级人工裁决。
            candidate = self._submitResultCandidate(run, report)
            # P1-2（评测报告 G-3）验收门：判定 → 不达标带 missing 回炉一次 →
            # 再不达标置 failed（cause=acceptance_failed，产出不作合格结果回流）；
            # 判定器不可用诚实降级（completed + acceptance.skipped 标注）。
            verifyChannel = getattr(agent, "llm_client", None)
            gate = await runAcceptanceLoop(
                run,
                chatFn=doMemberChat,
                verifyChannel=getattr(verifyChannel, "chat", None),
                firstReport=report,
            )
            if gate.info is not None:
                run.acceptance = gate.info
            if gate.failedReason:
                self._rejectCandidateForRun(run, candidate, gate.failedReason)
                run.cause = gate.cause
                raise RuntimeError(gate.failedReason)
            report = gate.report
            # P1-3（评测报告 G-5）监督评审相位：reviewMode=supervisor 时集成前评审；
            # 不通过带 findings 回炉一次，仍不通过置 failed（cause=review_failed）；
            # 评审器不可用诚实降级（completed + review.skipped 标注）。
            review = await runReviewLoop(
                run,
                chatFn=doMemberChat,
                verifyChannel=getattr(verifyChannel, "chat", None),
                firstReport=report,
            )
            if review.info is not None:
                run.review = review.info
            if review.failedReason:
                self._rejectCandidateForRun(run, candidate, review.failedReason)
                run.cause = review.cause
                raise RuntimeError(review.failedReason)
            report = review.report
            # 终稿回填候选（回炉/评审修正后的完整产出），再走主侧审批 + CAS 合入
            candidate = self._candidates.resubmitCandidate(candidate.candidateId, report)
            mergeOutcome = await self._mergeCandidateForRun(run, candidate)
            if not mergeOutcome.get("merged"):
                run.cause = mergeOutcome.get("cause") or "merge_failed"
                raise RuntimeError(str(mergeOutcome.get("error") or "结果合入未完成"))
            run.report = candidate.content
            transitionRun(run, SUBAGENT_COMPLETED, cause="candidate_merged")
            run.finished_at = time.time()
            # P2-2 待办清偿：外部成员代码产出接入演化提案通道（失败只留痕）。
            # 此处候选已合入、run 已定案 completed——提案通道任何异常都不得改写终态。
            self._proposeExternalPatchForRun(run, initiator_agent, candidate)
        except asyncio.CancelledError:
            # 取消不是「没发生」：`CancelledError` 继承 `BaseException`，改前那一条
            # `except Exception` 抓不到它——run 就永久停在 running，槽位被占死（K 条）。
            # 现写终态、释放槽位，然后**照常上抛**：吞掉取消既是教义第 2 条的禁物，
            # 也会让 asyncio 的取消语义失真（外层以为没被取消）。
            transitionRun(run, SUBAGENT_FAILED, cause=SUBAGENT_CAUSE_CANCELLED)
            run.cause = SUBAGENT_CAUSE_CANCELLED
            _cancelNote = getattr(run, "cancel_note", "") or "父任务被取消"
            run.error = (f"subagent_cancelled（{_cancelNote}；子任务未跑完；"
                         "派生槽已释放，可直接重派）")
            run.report = self._partialHandback(contentBuffer)
            run.finished_at = time.time()
            raise
        except Exception as e:  # noqa: BLE001 - 子 Agent 故障隔离
            logger.warning("Swarm: 子 Agent %s 执行失败: %s", run.subagent_id, e)
            transitionRun(run, SUBAGENT_FAILED, cause=run.cause or "execution_failed")
            run.error = str(e)
            run.report = self._partialHandback(contentBuffer)
            run.finished_at = time.time()
        finally:
            # 台账终态与蜂群终态同一个落点：`completed`/`failed`/超时/取消都从这里收尾，
            # 缺一条就在台账里留一行永久 running 的幽灵（L 条的另一副面孔）。
            closeSubagentRun(ledgerRunId, run.status, run.cause)
            # H-4：终态事件入账（成败/超时/取消都从这里落，不留幽灵）；
            # error 摘要随行（cause 为空时它是唯一起因线索；截断防正文进账本）
            self._logRunEvent(run, "terminal", {
                "status": run.status, "cause": run.cause,
                "terminal_quality": getattr(run, "terminal_quality", ""),
                "error": (run.error or "")[:EVENT_ERROR_SUMMARY_CHARS],
                "duration_ms": round(run.duration * 1000, 3),
            })
            # B1：本 run 作为父 run 终结时，对其名下未销账的子结果投递单补投一次
            #（子结果到时父已收工的静默丢失口子在此收口）。
            try:
                self._deliveryCatchUp(run.subagent_id)
            except Exception as e:  # noqa: BLE001 - 补投失败不阻断终态收尾
                logger.debug("Swarm: 投递补扫失败 (%s): %s", run.subagent_id, e)
            # B4：终态即出队（队列只持排队中的 run；软出队，不在队不抛）。
            _runQueue().dequeue(run.subagent_id)
            self._endMemberTrace(recorder, memberSpanId, run)
            reset_subagent_depth(depth_token)
            resetCurrentSubagentId(subagentIdToken)
            set_subagent_tool_allowlist(None)
            self._restoreCostContext(prevCostCtx)
            # B3：run 已终态，外部成员适配器登记随之摘除（防跨 run 复用/泄漏）。
            with self._lock:
                registeredAdapter = self._externalAdapters.pop(run.subagent_id, None)
            # P1 移交清偿：终态即释放外部执行体——池接入时 release 归还进程
            # 待复用，直启时 terminate 收尾；不释放会让池名额只增不减（4 个
            # run 后永久排队）。
            if registeredAdapter is not None:
                self._releaseExternalAdapter(registeredAdapter[0])

        await self._broadcast(
            run,
            "subagent_completed",
            {
                "subagent_id": run.subagent_id,
                "agent_id": run.agent_id,
                "agent_name": run.agent_name,
                "status": run.status,
                "report": run.report,
                "error": run.error,
                "depth": run.depth,
                "duration": run.duration,
                "node_id": run.node_id,
                "execution_id": run.execution_id,
                "trace_id": run.trace_id,
                "parent_trace_id": run.parent_trace_id,
                # S10：团队溯源标（前端 SubAgentPanel 团队徽标）
                "team_id": run.team_id,
                "team_role": run.team_role,
            },
        )

        # 池归档通道：报告进入发起者上下文池，供后续语义召回
        self._archive_to_pool(initiator_agent, run)
        # 终态回灌通道：带正文投递发起者会话邮箱，供其 loop 下一轮排空
        self._notifyParentMail(run)

    @staticmethod
    def _extract_text(response: Any) -> str:
        """从 Agent.chat 返回值提取文本（dict{"text"} / str / 对象.content）"""
        if isinstance(response, dict):
            return str(response.get("text", ""))
        if hasattr(response, "content"):
            return str(response.content)
        return str(response) if response is not None else ""

    @staticmethod
    def _partialHandback(contentBuffer: List[str]) -> str:
        """失败交接（工具清单 3.1-3 续）：取失败前已流式产出的 content 尾部。

        父代拿到的失败 run 不再只有一句 error——已产出的部分分析随 report
        与终态邮箱一并上行，续跑（continue_subagent）时也是现成的上下文。
        截尾 4000 字符：交接件是给父代续判的抓手，不是全文存档（全文在
        member 会话里，信封带 recall 指针）。
        """
        partial = "".join(contentBuffer).strip()
        if not partial:
            return ""
        return partial[-4000:]

    def _make_emitter(
        self, run: SubAgentRun, contentBuffer: Optional[List[str]] = None
    ) -> StreamEmitter:
        """构造流式发射器：子 Agent 的 content/reasoning chunk → SUBAGENT_CHUNK 事件

        发射器由 ChatPipeline 在异步流式循环中同步调用，此处用 create_task
        调度广播（chunk 级 fire-and-forget 可接受，不阻塞生成循环）。

        P2（工具清单 3.1-3 续）：传入 contentBuffer 时同步累积 content chunk——
        失败交接用它取「失败前已产出的部分报告」；只认 content（reasoning 是
        思考过程，不是可交接的产出）。
        """

        _fire_refs: set = set()  # 批 X2：强引用集——事件循环对 Task 只持弱引用

        def _reap(task):
            _fire_refs.discard(task)

        def emitter(event_type: str, data: Any) -> None:
            # 卡死时钟的进度信号：chunk 到达 = member 活着（content 是产出，
            # reasoning 也是生命迹象——模型仍在工作）
            run.last_progress_at = time.monotonic()
            if contentBuffer is not None and event_type == "content" and isinstance(data, str):
                contentBuffer.append(data)
            # F2（设计文档 §3.2，断点 4）：chunk 元数据同步入 H-4 账本——只记
            # 类型与长度不记正文（H-4 纪律不变），chunk 与 tool_call/permission/
            # terminal 同账本同 seq，先后可判定；fail-open 由 _logRunEvent 兜住。
            self._logRunEvent(run, "member_chunk", {
                "chunk_type": event_type,
                "length": len(data) if isinstance(data, str) else 0,
            })
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            task = loop.create_task(
                self._broadcast(
                    run,
                    "subagent_chunk",
                    {
                        "subagent_id": run.subagent_id,
                        "agent_name": run.agent_name,
                        "chunk_type": event_type,
                        "data": data,
                    },
                )
            )
            _fire_refs.add(task)
            task.add_done_callback(_reap)

        return emitter

    async def _broadcast(self, run: SubAgentRun, event_name: str, payload: Dict[str, Any]) -> None:
        """向聊天会话广播子 Agent 事件；无 session 或同步管理器不可用时静默跳过"""
        if not run.session_id:
            return
        try:
            from neurova.sync.session_sync_manager import (
                EventType,
                SessionEvent,
                SYSTEM_ACTOR_SWARM,
                get_session_sync_manager,
            )

            mgr = get_session_sync_manager()
            mgr.register_or_create_session(session_id=run.session_id, user_id=SYSTEM_ACTOR_SWARM)
            event = SessionEvent(
                event_type=EventType(event_name),
                session_id=run.session_id,
                source_channel="swarm",
                payload=payload,
            )
            await mgr.broadcast_event(run.session_id, event)
        except Exception as e:  # noqa: BLE001 - 广播失败不影响主流程
            logger.debug("Swarm: 事件广播失败 (%s): %s", event_name, e)
