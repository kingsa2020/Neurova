"""
ChatPipeline — 对话流程管线

从 Agent.chat() 提取的深度模块（Phase 5 重构）。

将 chat() 的 ~580 行拆分为独立可测试的步骤：
1. Pre-LLM 检查（ToolMemory、技能获取、NL合成）
2. 检索与上下文构建（UnifiedRetriever、结晶经验、ContextOrchestrator）
3. LLM 调用（Agent Loop + 自动续写）
4. 后处理（文本工具调用、历史更新、轨迹记录）

设计原则：
- 深度模块：小接口，深实现
- 依赖注入：通过 agent_ref 访问 Agent 实例的属性
- 可独立测试：不依赖 Agent 类的完整初始化
"""

from neurova.core.logger import get_logger
from neurova.skills.library_service import agentLibrary
from neurova.core.lazy_singleton import lazySingleton
from neurova.core.tenant_scope import resolve_tenant
from neurova.agent.chat_context import ChatContext as ChatContext
from neurova.agent.chat_llm import (
    ChatLlmMixin,
    _THINKING_DIRECTIVES as _THINKING_DIRECTIVES,
    _TRUNCATED_FINISH_REASONS as _TRUNCATED_FINISH_REASONS,
    _is_length_truncated as _is_length_truncated,
    _recordFinishOutcome as _recordFinishOutcome,
    _recordFinishReason as _recordFinishReason,
    _thinking_directive as _thinking_directive,
)
from neurova.agent.chat_streaming import ChatStreamingMixin
from neurova.agent.chat_finalization import ChatFinalizationMixin
from neurova.agent.chat_lifecycle import ChatLifecycleMixin
from neurova.agent.chat_retrieval import (
    ChatRetrievalMixin,
    _active_memory_enabled as _active_memory_enabled,
    _adaptive_retrieval_enabled as _adaptive_retrieval_enabled,
    _compilePastSeekingPattern as _compilePastSeekingPattern,
    _is_past_seeking as _is_past_seeking,
    _parse_sub_queries as _parse_sub_queries,
)
from neurova.agent.chat_knowledge import ChatKnowledgeMixin
from neurova.agent.chat_preflight import ChatPreflightMixin
from neurova.agent.chat_tooling import ChatToolingMixin
from neurova.agent.chat_compaction import (
    ChatCompactionMixin,
    _COOLDOWN_REPLAY_LIMIT as _COOLDOWN_REPLAY_LIMIT,
    _COMPACT_TOOL_KEEP_RECENT as _COMPACT_TOOL_KEEP_RECENT,
)
from neurova.agent.chat_attachments import (
    ChatAttachmentMixin,
    composeUnparseableAttachmentNotice as composeUnparseableAttachmentNotice,
)
from typing import Any, Callable, Dict, List, Optional, Tuple
import asyncio
import uuid

from neurova.agent.crystallized_experience_manager import CrystallizedExperienceManager
from neurova.agent.memory_retrieval_chain import MemoryRetrievalChain, RetrievalContext, RetrievalStrategy
from neurova.agent.retriever_adapters import (
    CacheRetrieverAdapter,
    FallbackRetrieverAdapter,
    MoERetrieverAdapter,
    UnifiedRetrieverAdapter,
)
from neurova.agent.knowledge_retriever_adapter import KnowledgeRetrieverAdapter
from neurova.agent.gates import terminationNotice
from neurova.agent import continuation_rounds, failed_turn_landing, legacy_call
from neurova.agent.continuation_hint import isApiConfigError
from neurova.agent.tkg_retriever_adapter import TKGRetrieverAdapter
from neurova.agent.tool_execution_manager import ExecutionStatus, TimeoutStrategy, ToolExecutionManager
from neurova.agent.actionability import evaluate_actionability, get_actionability_config
from neurova.agent.turn_origin import (
    TurnOrigin,
    is_machine_origin,
    is_machine_origin_value,
    resolve_turn_origin,
)
from neurova.voice_context_module import VOICE_CONTEXT_KEY

logger = get_logger(__name__)


# ── 思考程度（light/standard/deep）→ 系统提示指令 ──────────────
# 提示词方式对所有模型通用；standard 为默认行为不注入


# 输出因长度被截断的 finish_reason 变体：OpenAI 兼容网关口径不一（length /
# max_tokens / MAX_TOKENS），严格 =="length" 会漏判导致截断不续写（飞书等渠道
# 非流式"输出截断"根因之一）。对齐流式侧 openai_loop.py 的判定集合。

# S6 压缩纪律：压缩视图里保留原文的最新工具结果条数（更早的换有界投影）。
# 具名常量——阈值尺度不散落字面量。

# S15 压缩失败冷却：从时间线重建冷却态时的重放窗口（最近 N 条事件足够覆盖
# "连续冷却事件 + 其间的成功压缩事件"）。具名常量——阈值尺度不散落字面量。

# 附件分派三类集合与图像切片拼法的**实现在** `attachment_turn_injection`（单个事实源）；
# 这里保留同名模块级引用，既有消费方与判据的取数面不变。
from neurova.agent.attachment_turn_injection import (  # noqa: E402
    AUDIO_ATTACHMENT_FILE_TYPES,
    MEDIA_ATTACHMENT_FILE_TYPES,
    visionImagePart as _visionImagePart,
)


class ChatPipeline(ChatAttachmentMixin, ChatCompactionMixin, ChatPreflightMixin, ChatToolingMixin, ChatRetrievalMixin, ChatKnowledgeMixin, ChatLlmMixin, ChatStreamingMixin, ChatFinalizationMixin, ChatLifecycleMixin):
    """对话流程管线

    通过 agent_ref 访问 Agent 实例的：
    - config, memory_agent, context_orchestrator
    - tool_memory, skill_manager, tool_synthesizer
    - unified_retriever, crystallizer, trace_manager
    - loop, llm_client, tool_executor
    - post_chat_pipeline, _trajectory_recorder, idle_tracker
    - _current_reasoning, _tool_messages_list
    """

    def __init__(self, agent_ref):
        self._agent = agent_ref
        # 初始化 ToolExecutionManager（深度模块）
        self._tool_execution_manager = ToolExecutionManager()
        # 初始化 MemoryRetrievalChain（深度模块）
        self._memory_retrieval_chain = MemoryRetrievalChain()
        self._init_memory_retrieval_chain()
        # 初始化 CrystallizedExperienceManager（深度模块）
        # Bug 4 修复: 注入 memory_manager(有 recall() 方法) 而非 memory_agent(MemCore,无 recall)
        # Bug 5 修复: 传入 agent_id/user_id 用于缓存键隔离,防止跨用户污染
        self._crystallized_experience_manager = CrystallizedExperienceManager(
            crystallizer=self.crystallizer,
            memory_manager=getattr(self._agent, "memory_manager", None),
            agent_id=getattr(self.config, "agent_id", None),
            user_id=getattr(self.config, "user_id", None),
        )
        # S15 压缩失败冷却：按 session_id 的内存缓存（首见会话从时间线重建，
        # 事实源在时间线盘上——重启不丢）。同一管线实例跨轮复用。
        self._compactionCooldowns = {}
        logger.debug(
            "ChatPipeline initialized with ToolExecutionManager, MemoryRetrievalChain, and CrystallizedExperienceManager"
        )


    # ---- 属性代理 ----
    @property
    def config(self):
        return self._agent.config

    @property
    def memory_agent(self):
        return self._agent.memory_agent

    @property
    def context_orchestrator(self):
        return self._agent.context_orchestrator

    @property
    def tool_memory(self):
        return getattr(self._agent, "tool_memory", None)

    @property
    def skill_manager(self):
        return getattr(self._agent, "skill_manager", None)

    @property
    def tool_synthesizer(self):
        return getattr(self._agent, "tool_synthesizer", None)

    @property
    def unified_retriever(self):
        return getattr(self._agent, "unified_retriever", None)

    @property
    def crystallizer(self):
        return getattr(self._agent, "crystallizer", None)

    @property
    def crystallized_experience_manager(self):
        return self._crystallized_experience_manager

    @property
    def trace_manager(self):
        return getattr(self._agent, "trace_manager", None)

    @property
    def loop(self):
        return getattr(self._agent, "loop", None)

    @property
    def llm_client(self):
        return getattr(self._agent, "llm_client", None)

    @property
    def tool_executor(self):
        return getattr(self._agent, "tool_executor", None)

    @property
    def tool_execution_manager(self):
        """工具执行管理器（深度模块）"""
        return self._tool_execution_manager

    @property
    def memory_retrieval_chain(self):
        """记忆检索责任链（深度模块）"""
        return self._memory_retrieval_chain

    @property
    def post_chat_pipeline(self):
        return getattr(self._agent, "post_chat_pipeline", None)

    @property
    def idle_tracker(self):
        return getattr(self._agent, "idle_tracker", None)

    @property
    def session_manager(self):
        return getattr(self._agent, "session_manager", None)

    @property
    def _trajectory_recorder(self):
        return getattr(self._agent, "_trajectory_recorder", None)

    @property
    def session_sync_manager(self):
        """获取 SessionSyncManager（延迟导入）"""
        try:
            from neurova.sync.session_sync_manager import get_session_sync_manager

            return get_session_sync_manager()
        except Exception as e:
            logger.debug("SessionSyncManager 导入失败: %s", e)
            return None

    # ══════════════════════════════════════════════════════════════
    def _composeAttachmentNotice(self, **kwargs) -> str:
        """读取 façade 当前 notice 构造器，保留既有 monkeypatch 接缝。"""
        return composeUnparseableAttachmentNotice(**kwargs)

    def _actionabilityConfig(self):
        """读取 façade 当前配置入口，保留既有 monkeypatch 接缝。"""
        return get_actionability_config()

    def _agentLibrary(self, agent_id):
        """读取 façade 当前技能库入口，保留既有 monkeypatch 接缝。"""
        return agentLibrary(agent_id)

    # 主入口
    # ══════════════════════════════════════════════════════════════

    async def execute(self, ctx: ChatContext) -> Dict[str, Any]:
        """执行完整管线；异常和取消也必须终结任务证据。"""
        from neurova.skills.creation_governance import finish_task
        from neurova.core.steer_queue import get_active_turn_registry
        from neurova.core.turn_context import set_turn_channel, set_turn_chat_scope
        from neurova.collaboration.memory_scope import scope_tag_for_turn, turnScopeContext

        # QwenPaw 对照批 B11：本轮来源渠道盖章（技能 manifest 的 channels 过滤读它）
        try:
            set_turn_channel((ctx.metadata or {}).get("source_channel"))
            set_turn_chat_scope(scope_tag_for_turn(**turnScopeContext(ctx.metadata, ctx.session_id)))
        except Exception:  # noqa: BLE001 - 渠道盖章失败不阻断主流程
            pass

        completed = False
        # P2（loop 对照 #5）：登记"回合进行中"——请求入口据此把 turn 期间的
        # 新输入作为插话并入本回合，而不是并发开第二个回合（loop 单例的轮次态
        # 会被踩踏，Issue #268 形态）。
        get_active_turn_registry().markStarted(ctx.session_id)
        try:
            result = await self._execute_steps(ctx)
            completed = (ctx.execution_completed is True
                         and bool(ctx.reply and ctx.reply.strip())
                         and getattr(ctx, "tool_decision", "") != "cancelled")
            return result
        except BaseException as exc:  # noqa: BLE001 - 只加一次落点，不改故障语义
            await self._landFailedTurn(ctx, exc)
            raise
        finally:
            get_active_turn_registry().markEnded(ctx.session_id)
            try:
                finish_task(self._agent, ctx.user_input, completed=completed)
            except Exception as finish_err:
                # 批 R2：finish_task 在 finally 里裸奔——证据库写失败会顶掉
                # 已生成的回复（或顶替真实异常带偏排障方向），只留痕不外抛
                logger.warning(
                    "finish_task 收尾失败（不阻断回复路径）: %s", finish_err,
                    exc_info=True,
                )
            self._release_turn_scope()


    async def _execute_steps(self, ctx: ChatContext) -> Dict[str, Any]:
        """执行完整的对话管线

        请求级属主（`neurova_request_user_id`）**不在这里写**：原先这处补写会让
        渠道路径的"会话属主＝agent 属主"在回合内被 `meta['user_id']`（发送者）覆盖，
        于是渠道会话落进一个谁也不匹配的命名空间、控制台看不见（Issue #290 Wave H-W0
        修好的那条visibility 又被吃掉）。写它的正确位置是请求边界（`api/endpoints/chat.py`
        与 `channels/channel_router.py`），见 §6-121 (b) 乙案与 §6-145。
        """
        # 成本记账归属：把本轮 agent/session/turn 写入 ContextVar，
        # 深层 LLMClient 在同步/流式同任务上下文内直接读取，无需逐层透传。
        try:
            from neurova.models.cost_tracking import set_llm_cost_context

            set_llm_cost_context(
                agent_id=getattr(self.config, "agent_id", None)
                or getattr(self._agent, "id", None),
                session_id=ctx.session_id,
                turn_id=ctx.trace_id,
            )
        except Exception:
            logger.debug("成本记账上下文注入失败（忽略）", exc_info=True)

        self._init_agent_state(ctx)

        # Step 0: 记录活动 + 轨迹
        await self._step_activity_tracking(ctx)

        # Step 0.5: Pre-LLM 检查
        await self._step_pre_llm_checks(ctx)

        # Step 0.7 (R-3): 附件注入——在 build_context 之前并入 user_input，
        # 否则 LLM 拿到的是构建上下文时的旧输入（附件内容永远进不了模型）。
        await self._step_inject_attachments(ctx)

        # Step 0.8: 用户消息提前落盘——刷新/掉线后本轮不再是一片空白
        await self._step_persist_user_early(ctx)

        # Step 1: 检索与上下文构建
        await self._step_retrieve_and_build_context(ctx)
        # 图像切片在此挂到 context（text 已在注入时并入 user_input）
        self._flush_vision_attachments(ctx)

        # Step 3: LLM 调用（含自动续写）
        await self._step_llm_call(ctx)

        # Step 3.5: 生成后事实回查（W5）——必须在回复定稿之前：后处理第一步就把
        # reply 落盘，事后再改文本会让会话盘与返回体各说各话
        self._applyAnswerFactGuard(ctx)

        # Step 4: 后处理
        await self._step_post_processing(ctx)

        # Step 5: 广播最终回复到 SessionSyncManager
        replyFinalSynced = await self._sync_final_reply(ctx)
        if isinstance(ctx.result, dict):
            # 渠道回发据此决定是否补发 AGENT_REPLY（未广播成功不得谎报已同步）
            ctx.result["reply_final_synced"] = bool(replyFinalSynced)

        return ctx.result
