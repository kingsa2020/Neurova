# -*- coding: utf-8 -*-
"""ChatPipeline 轮次状态、提前落盘、同步与失败收尾。"""
import asyncio
import uuid
from typing import Any, Dict

from neurova.agent import failed_turn_landing
from neurova.agent.chat_context import ChatContext
from neurova.core.logger import get_logger

logger = get_logger(__name__)


def _traceSafeMetadata(metadata: Any) -> Any:
    """轨迹 metadata 视图：剔除不可 JSON 序列化的可调用对象（event_emitter 回调等）。

    轨迹 `save_trace` 走 `json.dumps`——callable 入 metadata 会使整条轨迹落盘失败
    （"Object of type function is not JSON serializable"）。写入轨迹前统一走这里。
    """
    if not isinstance(metadata, dict):
        return metadata
    return {k: v for k, v in metadata.items() if not callable(v)}


class ChatLifecycleMixin:
    """轮次生命周期与同步行为。"""

    @staticmethod
    def _release_turn_scope() -> None:
        """轮末解绑本轮取消令牌（这里是唯一的收尾点，异常与取消也过）。

        轮首换新（`reset_turn_tool_messages`）只解决"上一轮置位的那个对象不再被用"，
        不解决"它**还在**"：不换新的调用方（同进程里下一个无轮次上下文的执行体）
        取到的仍是那只已置位的令牌，于是刚起的进程被上一轮的理由杀掉
        （`LocalExecutor.exec` 的 `exit_code -9`）。解绑后它们拿到 `None`，
        按"无令牌"处置：能跑，只是不可被轮次取消。
        """
        from neurova.core.cancel_token import clearTurnCancelToken
        from neurova.core.turn_context import resetTurnExecutionAnchor, set_turn_chat_scope

        clearTurnCancelToken()
        set_turn_chat_scope(None)
        # 中断锚点已在失败落点读过并写进会话；轮末换新避免残留给同任务后续执行体。
        resetTurnExecutionAnchor()

    async def _landFailedTurn(self, ctx: ChatContext, exc: BaseException) -> None:
        """失败轮落点（实现见 `agent/failed_turn_landing.py`）。"""
        return await failed_turn_landing.landFailedTurn(self, ctx, exc)

    async def _step_persist_user_early(self, ctx: ChatContext):
        """Step 0.8：LLM 开口之前，先把本轮用户消息落到会话盘。

        位置为什么在这：必须在 `_step_pre_llm_checks` **之后**（被治理或配额拒掉的
        回合，不该留下一条无人回答的用户消息），又必须在 `_step_inject_attachments`
        **之后**（落盘的要是并入附件后的最终形态，与模型看到的保持一致）。
        落盘实现见 `agent/failed_turn_landing.persistUserMessageEarly`——热文件的
        尺寸受 perf gate 约束，新逻辑不进这里（与 `_landFailedTurn` 同一处置）。

        返回的会话 id 与本轮「已落盘」标记要回写进 ctx：回合末那一次写据此只补
        assistant，同一条用户消息才不会落两遍。

        P1-6c：/replay 重放时用户消息**已在盘上**——跳过提前落盘（同一条
        用户消息不落两遍），回合末只补 assistant。
        """
        if isinstance(ctx.metadata, dict) and ctx.metadata.get("replay"):
            ctx.user_message_persisted = True
            return
        persisted = failed_turn_landing.persistUserMessageEarly(
            ctx, getattr(self._agent, "memory_agent", None)
        )
        if persisted:
            ctx.user_message_persisted = True
            ctx.session_id = persisted

    async def _sync_final_reply(self, ctx: ChatContext) -> bool:
        """广播最终回复到 SessionSyncManager；返回是否真正写入会话历史。"""
        if not ctx.reply:
            return False

        from neurova.sync.session_sync_manager import EventType as _ET

        # E2 隐私门控：定稿事件同样携带工具摘录，出口一律过脱敏。
        from neurova.security.privacy_gate import redact_tool_messages_for_channel

        return await self._sync_event(
            ctx,
            _ET.AGENT_REPLY,
            {
                "content": ctx.reply,
                "reasoning": self._agent.current_reasoning,
                "tool_messages": redact_tool_messages_for_channel(self._collect_tool_messages()),
                "metadata": ctx.metadata,
            },
        )

    async def _sync_event(self, ctx: ChatContext, event_type: Any, payload: Dict[str, Any]) -> bool:
        """通用事件广播方法；仅在事件被会话同步管理器接受并写入历史时返回 True。

        `broadcast_event` 在会话缺失/序列化预检失败时返回 0 且不给事件盖章，发送侧
        失败由 gather 吞掉；`event.seq` 由 `add_event` 在同锁内盖章，因此它是"事件
        确实进入历史"的单点判据。异常在此告警并按失败返回，调用方据此决定兜底。
        """
        sync_manager = self.session_sync_manager
        if not sync_manager:
            return False

        try:
            from neurova.sync.session_sync_manager import SessionEvent

            # S2 修复 (Critical #2/#3 split-brain): 用 register_or_create_session
            # 注册 ctx.session_id (而非 create_session 生成新 ID),保证文件层
            # (SessionManager) 与内存层 (SessionSyncManager) session_id 收敛.
            session_id = ctx.session_id or "default"
            user_id = (ctx.metadata or {}).get("user_id", "anonymous")
            sync_manager.register_or_create_session(
                session_id=session_id,
                user_id=user_id,
                agent_id=self.config.agent_id,
                metadata={"source": "chat_pipeline"},
            )

            # 源侧净化：AGENT_REPLY 的 payload.metadata 来自 ctx.metadata，
            # 其中 event_emitter 是 callable（蜂群流式透传）。函数对象入历史后，
            # WS 连接回放历史时 to_json() 必然炸（"function is not JSON
            # serializable"，每次连接固定一次）。此处剥离 callable；
            # SessionEvent.to_dict 另有 _json_safe 边界兜底（双保险）。
            safe_payload: Dict[str, Any] = {
                k: v for k, v in payload.items() if not callable(v)
            }
            metadata = safe_payload.get("metadata")
            if isinstance(metadata, dict):
                safe_payload["metadata"] = _traceSafeMetadata(metadata)

            # 创建事件
            event = SessionEvent(
                event_type=event_type,
                session_id=session_id,
                source_channel="agent",
                payload=safe_payload,
            )

            # 广播事件
            await sync_manager.broadcast_event(session_id, event)
            return event.seq is not None

        except Exception as e:
            # WARN #2 修复: 升级 debug → warning + exc_info=True.
            # 原 logger.debug 吞掉异常,丢失堆栈,运维无法定位广播失败根因.
            # 事件同步失败非致命 (不影响主对话流程),但应可观测.
            logger.warning("SessionSyncManager event sync failed: %s", e, exc_info=True)
            return False

    def _init_agent_state(self, ctx: ChatContext):
        """初始化 Agent 的临时状态（经 Agent 轮次级显式 API，P3-c 收窄）"""
        # 工具结果广播标志是回合级状态（落在 ctx，同 agent 并发回合互不串扰）。
        ctx.sync_tool_events_emitted = False
        ctx.sync_tool_events_failed = False
        self._agent.set_current_reasoning(None)
        self._agent.reset_tool_messages()
        # 能力缺口收件箱与工具消息账本同生命周期：同轮起点清空，
        # 否则上一轮的缺口会在这一轮无据重放一次合成（T-03）。
        from neurova.agent.capability_gap import clearCapabilityGap

        clearCapabilityGap(str(ctx.session_id or ""))
        # session_id 透传给工具层（蜂群工具派生子 Agent 时广播事件用）。
        # **身份不在这里写**（§6-163 裁定甲）：合并后"这一轮是谁"只由请求边界写一次
        # （HTTP `/v1/chat`、`/v1/chat/stream`、`console` REST/WS、`mobile_pairing`、渠道路由、
        # 工具与 MCP 侧各自的入口）。原先它在管线里按 `metadata['user_id']` 再写一遍，
        # 于是渠道路径的"会话属主"会在回合内被换成"发送者"——那是 §6-121 (b) 乙案的成因，
        # 现在两条通道已成一条，管线更不该出现第二个写点。
        self._agent.set_request_identity(
            user_input=ctx.user_input,
            session_id=ctx.session_id,
        )
        # B2：轮首在父上下文预绑定 TurnComputerState（子任务工具执行共享同一对象）
        try:
            from neurova.computer_use import task_state as _task_state

            _task_state.bindTurnComputerState()
        except Exception:  # noqa: BLE001 - 状态绑定失败不阻断对话
            pass
        # G2 目标写入面 ①：会话声明的目标（`metadata["goal"]`，与 thinking_effort
        # 同一注入面）。归一由 turn_context 单点负责；未声明即清槽——否则上一轮的
        # 目标会跨请求残留，把普通对话也拖进验收链。
        from neurova.core.turn_context import set_turn_goal

        set_turn_goal((ctx.metadata or {}).get("goal"))
        # 技能池隔离视图：装配轮级可见视图（tenant 共享库 + 当前会话用户
        # 私库 + agent 私库，就近优先）。public 是上架/安装源，不自动进视图；
        # 视图缺席（构建失败）时各消费点回退现状 agent 视图——装配失败绝不
        # 放大为对话失败。
        try:
            from neurova.core import turn_context as _tc
            from neurova.skills.skill_visibility import (
                build_turn_view,
                resolve_user_key,
                resolveTenantKey,
            )

            _md = ctx.metadata or {}
            _user_key = resolve_user_key(
                user_id=_md.get("user_id"),
                channel_user_id=_md.get("channel_user_id"),
                channel=_md.get("channel"),
            )
            _tenant_key = resolveTenantKey(
                tenant_id=_md.get("tenant_id"),
                user_id=_md.get("user_id"),
            )
            _view = build_turn_view(
                str(getattr(self._agent.config, "agent_id", "") or ""),
                _user_key,
                registry_skills=(
                    dict(getattr(self._agent, "_skill_registry", None).skills)
                    if getattr(self._agent, "_skill_registry", None) is not None
                    else None
                ),
                tenant_key=_tenant_key,
            )
            _tc.set_turn_skill_view(_view)
            # 需求 2 执行面闭环：视图在场但 registry 缺席的用户库/公共库副本
            # 物化为可执行体（仅带 tool_sequence 的条目；元目类目录条目留在
            # 发现面——与 marketplace 未安装条目同语义）。registry 同名先到
            # （agent 层/内置）跳过，幂等。
            _reg = getattr(self._agent, "_skill_registry", None)
            if _reg is not None:
                try:
                    from neurova.skills.market_registry import restore_library_skills_for_turn

                    restore_library_skills_for_turn(_reg, _view)
                except Exception:
                    logger.debug("库技能执行桥物化失败（不放大为对话失败）", exc_info=True)
        except Exception:
            logger.debug("技能可见视图装配失败（回退现状 agent 视图）", exc_info=True)
        # [蜂群流式] event_emitter 允许经 metadata 透传（Agent.chat 未显式
        # 传参时）， SwarmManager 以 metadata 携带发射器，此处提取到 ctx
        if ctx.event_emitter is None and isinstance(ctx.metadata, dict):
            candidate = ctx.metadata.get("event_emitter")
            if callable(candidate):
                ctx.event_emitter = candidate
        # Web 实时观察面独立于外部出站流：渠道即使关闭平台流式，也走流式
        # 管线把思考/工具/正文增量广播到会话事件（正文外发仍按原配置整条发）。
        if (
            isinstance(ctx.metadata, dict)
            and ctx.metadata.get("emit_session_sync")
            and not ctx.stream
        ):
            ctx.stream = True

    async def _step_activity_tracking(self, ctx: ChatContext):
        """记录活动、会话恢复、轨迹启动"""
        # 递增对话轮次（经 Agent 显式 API）
        self._agent.increment_turn_count()

        # P2-11：会话身份快照冻结——
        # 同会话首轮取 {soul, personality, constitution} 快照并缓存，之后
        # 轮次复用冻结值（身份文件/进化写入不漂移当前 prompt，下次会话
        # 生效）；build_context 消费 agent._frozen_identity_snapshot。
        try:
            from neurova.agent.session_snapshot import get_session_snapshot_cache

            self._agent._frozen_identity_snapshot = get_session_snapshot_cache().get(
                self._agent, session_id=ctx.session_id
            )
        except Exception as e:  # noqa: BLE001 - 快照故障退回活值路径
            logger.debug("身份快照冻结跳过: %s", e)

        # 会话历史恢复
        # 当调用方通过 metadata.history 提供了对话历史时，跳过 session_manager 恢复
        # 因为调用方的历史是权威来源，session_manager 可能包含过期/重复数据
        caller_provided_history = (
            ctx.metadata
            and isinstance(ctx.metadata, dict)
            and "history" in ctx.metadata
        )

        # 轨迹记录启动
        if self._trajectory_recorder:
            ctx.trace_id = self._trajectory_recorder.start_trace(
                session_id=ctx.session_id or "default",
                agent_id=self.config.agent_id,
                user_id=(ctx.metadata or {}).get("user_id", "anonymous"),
                metadata=_traceSafeMetadata(ctx.metadata),
            )
            self._trajectory_recorder.record_event(
                trace_id=ctx.trace_id,
                event_type="user_input",
                data={"user_input": ctx.user_input[:500]},
            )

        # P1-10 写入围栏: trace 启动后接管会话写入权（writer=run:<trace_id>），
        # 恢复/写入均在本 run 的权属下进行；并行旧 run 的落盘会被围栏拒绝。
        # 时序（复审修正）：必须在 trace_id 生成之后 claim，writer_id 才能关联轨迹
        if ctx.session_id:
            try:
                from neurova.agent.history_fence import get_history_write_fence

                ctx.writer_claim = get_history_write_fence().claim(
                    self.config.agent_id,
                    ctx.session_id,
                    f"run:{ctx.trace_id or uuid.uuid4().hex[:12]}",
                )
            except Exception as e:  # noqa: BLE001 - 围栏故障退回无围栏路径
                logger.debug("写入围栏 claim 跳过: %s", e)
        if ctx.session_id and not caller_provided_history:
            await self._restore_session_history(ctx)

        # 记录活动，重置空闲计时
        if self.idle_tracker:
            self.idle_tracker.record_activity()

    async def _restore_session_history(self, ctx: ChatContext):
        """从 session 恢复对话历史"""
        try:
            record = self.session_manager.get_session(
                agent_id=self.config.agent_id,
                session_id=ctx.session_id,
            )
            if record and hasattr(record, "messages") and len(record.messages) > 0:
                saved_messages = [{"role": msg.role, "content": msg.content} for msg in record.messages]
                if len(saved_messages) > len(self._agent.conversation_history):
                    self._agent.conversation_history = saved_messages
                    logger.info("从 session %s 恢复了 %s 条对话历史", ctx.session_id, len(saved_messages))

            # T-10b（R1）：模型上下文的会话历史走**专用读 API**，它把落盘的
            # `metadata.tool_calls` 还原成 provider 合法的工具轮（assistant.tool_calls
            # + 配套 role="tool"）。旧 `get_recent_context` 的"只回 user/assistant"
            # 是展示/统计面共用的防回灌契约，模型面另立入口，两条各自成立。
            # 窗口大小取 `session_manager.RECENT_MODEL_CONTEXT_MAX_MESSAGES` 默认单源
            # （按落盘 user/assistant 行计数，不切工具轮——见该方法 docstring）。
            ctx.session_context = self.session_manager.get_recent_model_context(
                agent_id=self.config.agent_id,
                session_id=ctx.session_id,
            )

            # P1-6c：恢复侧核验——账本里「模型最后看到的视图」（信封+输入，
            # 字节级）应以此刻恢复出的末条 user 消息收尾；不一致即漂移，
            # 进健康读数（injection_ledger.restore_match）。账本缺席/故障
            # 不阻断恢复（会话无账本行时 restore_match=None）。
            try:
                from neurova.context.injection_ledger import matchRestoredView

                _restoredLastUser = next(
                    (m.get("content") for m in reversed(ctx.session_context or [])
                     if isinstance(m, dict) and m.get("role") == "user"),
                    None,
                )
                _restoreVerify = matchRestoredView(
                    ctx.session_id, str(_restoredLastUser or "")
                )
                note = getattr(self.context_orchestrator, "noteRestoreVerification", None)
                if callable(note):
                    note(_restoreVerify)
            except Exception as ledger_err:
                logger.debug("注入账本恢复核验跳过: %s", ledger_err)

            # P2-10：SessionStart 钩子（默认关，NEUROVA_SESSION_START_HOOKS=1 开）
            # ——会话恢复/首建时触发；副作用由外部脚本自担（预热/通知），fail-open。
            try:
                from neurova.core.hooks_engine import runSessionStartHooks

                await asyncio.to_thread(
                    runSessionStartHooks,
                    {
                        "session_id": ctx.session_id,
                        "agent_id": getattr(getattr(self, "config", None), "agent_id", None),
                        "restored_messages": len(ctx.session_context or []),
                    },
                )
            except Exception as session_hook_err:
                logger.debug("SessionStart 钩子跳过: %s", session_hook_err)
        except Exception as e:
            logger.warning("恢复 session %s 失败: %s", ctx.session_id, e)
