# -*- coding: utf-8 -*-
"""ChatPipeline 记忆检索、自适应召回与上下文组装。"""
from typing import Any, Dict, List, Optional

from neurova.agent.chat_context import ChatContext
from neurova.agent.knowledge_retriever_adapter import KnowledgeRetrieverAdapter
from neurova.agent.memory_retrieval_chain import RetrievalContext, RetrievalStrategy
from neurova.agent.retriever_adapters import (
    CacheRetrieverAdapter,
    FallbackRetrieverAdapter,
    MoERetrieverAdapter,
    UnifiedRetrieverAdapter,
)
from neurova.agent.tkg_retriever_adapter import TKGRetrieverAdapter
from neurova.core.lazy_singleton import lazySingleton
from neurova.core.logger import get_logger
from neurova.core.tenant_scope import resolve_tenant
from neurova.voice_context_module import VOICE_CONTEXT_KEY

logger = get_logger(__name__)


def applyExtraSystemPrompt(context: List[Dict], systemPrompt: Optional[str]) -> None:
    """A09-02：把调用方附加的系统提示并入/前置到上下文首条 system 消息。

    单点消费（只由 `_step_retrieve_and_build_context` 调用）：已有 system
    消息则前置合并（领域角色指令优先于基础段），否则在上下文头部插入一条。
    """
    text = str(systemPrompt or "").strip()
    if not text or not isinstance(context, list):
        return
    for message in context:
        if isinstance(message, dict) and message.get("role") == "system":
            existing = str(message.get("content") or "")
            message["content"] = f"{text}\n\n{existing}" if existing else text
            return
    context.insert(0, {"role": "system", "content": text})


def _adaptive_retrieval_enabled(agent: Any, ctx: "ChatContext") -> bool:
    """Adaptive Retrieval 开关（批次 4）：默认关闭。

    开启途径：ctx.metadata["adaptive_retrieval_enabled"]=True（请求级），
    或环境变量 NEUROVA_ADAPTIVE_RETRIEVAL=1/true/yes（进程级）。
    """
    import os

    env = (os.environ.get("NEUROVA_ADAPTIVE_RETRIEVAL") or "").strip().lower()
    if env in ("1", "true", "yes"):
        return True
    meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}
    return bool(meta.get("adaptive_retrieval_enabled"))
def _parse_sub_queries(text: str) -> List[str]:
    """从 LLM 输出解析子问题 JSON 数组（容忍代码围栏）；畸形输出返回 []。"""
    import json as _json
    import re as _re

    if not text:
        return []
    fence = _re.search(r"```(?:json)?\s*(.*?)\s*```", text, _re.S)
    raw = fence.group(1) if fence else text
    start = raw.find("[")
    end = raw.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    try:
        data = _json.loads(raw[start : end + 1])
    except Exception:  # noqa: BLE001 - LLM 输出不可信
        return []
    if not isinstance(data, list):
        return []
    return [str(item).strip() for item in data if str(item).strip()][:5]
def _active_memory_enabled() -> bool:
    """D3 门控：NEUROVA_ACTIVE_MEMORY=1（默认关——阻塞式深检索改变延迟行为）。"""
    import os as _os

    return _os.environ.get("NEUROVA_ACTIVE_MEMORY") == "1"
_PAST_SEEKING_PATTERN = None


@lazySingleton("_PAST_SEEKING_PATTERN")
def _compilePastSeekingPattern():
    """回溯型提问的正则（首次用到才编译，避开导入期成本）。"""
    import re as _re

    return _re.compile(
        "昨天|上次|之前|以前|上周|上个月|去年|历史|记得|聊过|说过|提到|"
        + "last time|previously|remember|yesterday|earlier|past",
        _re.IGNORECASE,
    )
def _is_past_seeking(text: str) -> bool:
    """确定性回溯型提问判据（无 LLM 成本）：时间回溯词 + 疑问/回忆意图。"""
    return bool(_compilePastSeekingPattern().search(text or ""))


class ChatRetrievalMixin:
    """记忆检索与上下文组装行为。"""

    def _init_memory_retrieval_chain(self):
        """初始化记忆检索责任链"""
        # 添加检索器（按优先级排序）

        # 1. UnifiedRetriever（最高优先级）
        if self.unified_retriever:
            adapter = UnifiedRetrieverAdapter(self.unified_retriever)
            self._memory_retrieval_chain.add_retriever(adapter)
            logger.debug("Added UnifiedRetrieverAdapter to retrieval chain")

        # 2. MoERetriever（中等优先级）
        if hasattr(self._agent, "memory_agent") and self._agent.memory_agent:
            moe_router = getattr(self._agent.memory_agent, "moe_router", None)
            if moe_router:
                adapter = MoERetrieverAdapter(moe_router)
                self._memory_retrieval_chain.add_retriever(adapter)
                logger.debug("Added MoERetrieverAdapter to retrieval chain")

        # 2.5 AnnotationRetriever（P2 标注闭环消费侧——人工修正的精准答案，
        # priority 5 最高权威：先于 Unified/MoE/Knowledge 注入上下文）
        try:
            from neurova.agent.annotation_retriever import register_annotation_retriever

            register_annotation_retriever(self._memory_retrieval_chain)
        except Exception as e:
            # 缺席必须是可见的（与 TKG/图检索两条分支同口径）：人工标注是最高权威
            # 检索源，"没挂上"等于本轮对话拿不到人工修正过的答案，不是无事发生。
            logger.error("AnnotationRetrieverAdapter 接入失败（本轮无人工标注可用）: %s", e)

        # 3. KnowledgeRetriever（知识库，中低优先级：记忆/MoE 之后、Cache 之前）
        try:
            from neurova.knowledge.repository import get_knowledge_repository

            knowledge_repo = get_knowledge_repository()
            if knowledge_repo is not None:
                knowledge_adapter = KnowledgeRetrieverAdapter(knowledge_repo)
                self._memory_retrieval_chain.add_retriever(knowledge_adapter)
                logger.debug("Added KnowledgeRetrieverAdapter to retrieval chain")
        except Exception as e:
            logger.warning("KnowledgeRetrieverAdapter 接入失败（知识库检索降级跳过）: %s", e)

        # 3.5 时效事实分支（priority 26）——权威在底座库（工单 012，灭 B01）
        # 旧装配是 `TemporalKGMemoryBridge(TemporalKnowledgeGraph())`：无参构造的 db_path
        # 默认 ":memory:"，这条分支每轮扫自己那张空表（命中恒 0），还可能每轮重造实例。
        # 现在读底座，形状契约不变（TKGRetrieverAdapter 只调 query_tkg_for_context）。
        try:
            from neurova.knowledge.foundation.knowledge_facts import get_knowledge_fact_store
            from neurova.knowledge.foundation.temporal_facts import TemporalFactReader

            reader = getattr(self._agent, "_temporalFactsReader", None)
            if reader is None:
                # 必须带本 agent 的域：读面的锚点查询（"这句在问谁"）是守卫式过滤，
                # agentId 为空即不过滤 ⇒ 从别人的库里挑出起点再往下答。
                reader = TemporalFactReader(get_knowledge_fact_store(),
                                            agentId=self._factDomain())
                try:
                    self._agent._temporalFactsReader = reader
                except Exception:
                    # 挂不上就每轮重造一个 reader：只多一次构造，不再退化成空表
                    logger.debug("时效事实读面无法挂到 agent 上（每轮重建）", exc_info=True)
            self._memory_retrieval_chain.add_retriever(TKGRetrieverAdapter(reader))
            logger.debug("Added TKGRetrieverAdapter to retrieval chain")
        except Exception as e:
            # 缺席必须是可见的：B01 能活这么久，就是因为这类失败只留一条 warning。
            logger.error("时效事实分支接入失败（本轮对话没有时效事实可读，不是没有相关事实）: %s", e)

        # 3.6 多跳图检索（priority 27）——读底座的递归 CTE，不读 JSON 属性图
        # （工单 013，灭 B04：图有覆盖率但答题时从不被用）。读面与时效分支同源，
        # 所以不会出现"图上说一套、事实库里说一套"。可关闸，但缺席必须是 ERROR 级读数。
        try:
            from neurova.agent.graph_retriever_adapter import GraphRetrieverAdapter
            from neurova.knowledge.foundation.graph_walk import (
                GRAPH_RETRIEVER_ENV,
                GraphFactWalker,
                GraphWalkConfig,
            )
            from neurova.knowledge.foundation.knowledge_facts import get_knowledge_fact_store

            if GraphWalkConfig.fromEnv().enabled:
                walker = getattr(self._agent, "_graphFactWalker", None)
                if walker is None:
                    walker = GraphFactWalker(get_knowledge_fact_store(),
                                             agentId=self._factDomain())
                    try:
                        self._agent._graphFactWalker = walker
                    except Exception:
                        logger.debug("图走查器无法挂到 agent 上（每轮重建）", exc_info=True)
                self._memory_retrieval_chain.add_retriever(GraphRetrieverAdapter(walker))
                logger.debug("Added GraphRetrieverAdapter to retrieval chain")
            else:
                logger.info("图检索分支按 %s 关闸跳过（有意的回退，不是故障）", GRAPH_RETRIEVER_ENV)
        except Exception as e:
            logger.error("图检索分支接入失败（本轮对话没有多跳事实可读，不是没有相关事实）: %s", e)

        # 4. CacheRetriever（低优先级）
        cache_adapter = CacheRetrieverAdapter()
        self._memory_retrieval_chain.add_retriever(cache_adapter)
        logger.debug("Added CacheRetrieverAdapter to retrieval chain")

        # 5. FallbackRetriever（最低优先级）
        if hasattr(self._agent, "memory_agent") and self._agent.memory_agent:
            adapter = FallbackRetrieverAdapter(self._agent.memory_agent)
            self._memory_retrieval_chain.add_retriever(adapter)
            logger.debug("Added FallbackRetrieverAdapter to retrieval chain")

        logger.info(
            f"MemoryRetrievalChain initialized with {len(self._memory_retrieval_chain.get_retrievers())} retrievers"
        )

    def _factDomain(self) -> str:
        """底座读面的 agent 域。

        与检索链其余各路取 agent_id 的口径一致（`getattr(config, "agent_id", ...)`）。
        取不到时落到 `"default"` 而**不是** `None`：`None` 在时效与多跳两条读面里是
        "不过滤锚点"，那正好是本次要灭的跨 agent 读口——默认到某个具体域不会越权读。
        """
        config = getattr(self._agent, "config", None)
        return str(getattr(config, "agent_id", "") or "default")

    def _retrievalMetadata(self, ctx: "ChatContext", **extra: Any) -> Dict[str, Any]:
        """三条检索路径（主路 / Active Memory 升级 / Adaptive 二次检索）的身份元数据单源。

        `agent_id` 是知识 adapter 的作用域：别名归一（W1）、脱靶登记（W2）、
        图锚（W3）都按它取数——缺了它归一与登记整段静默跳过，而图锚
        `subjectsMentionedIn(agentId=None)` 会不加 agent 过滤地从别人的主体表挑起点。
        取域口径与时效、多跳两条读面同源（`_factDomain`）。
        """
        metadata = {
            "session_id": ctx.session_id,
            "trace_id": ctx.trace_id,
            "role": (ctx.metadata or {}).get("role", "user"),
            "tenant_id": resolve_tenant(ctx.metadata),
            "agent_id": self._factDomain(),
        }
        # 部门分类白名单（specs/2026-11-07 批 E）：请求边界注入则透传三条读面；
        # 键不存在 = 未启用白名单，行为不变
        allowedCats = (ctx.metadata or {}).get("allowed_categories")
        if allowedCats is not None:
            metadata["allowed_categories"] = list(allowedCats)
        metadata.update(extra)
        return metadata

    async def _step_retrieve_and_build_context(self, ctx: ChatContext):
        """统一检索 + 结晶经验 + 上下文构建"""
        # 会话作用域**在此单点解析一次**，检索过滤与编排器入参共用同一份（批 3 的读侧口径）。
        # 此前它在两处各算各的——`_retrieve_memories` 里有，本函数直接用 `build_context` 的
        # 那几个 `chat_*` 入参却没有，于是这条链每次走到都抛 `NameError`（真实回合的上下文
        # 构建整段失败）。同源关系只能有一个持有者，见 §6-147。
        from neurova.collaboration.memory_scope import turnScopeContext

        _scopeCtx = turnScopeContext(ctx.metadata, ctx.session_id)

        # 启动推理链（使用独立字段，避免覆盖轨迹 trace_id —— A-12）
        if self.trace_manager:
            ctx.reasoning_trace_id = self.trace_manager.start_trace(ctx.user_input)

        # 统一检索
        await self._retrieve_memories(ctx, _scopeCtx)

        # 结晶经验检索
        await self._retrieve_crystallized_patterns(ctx)

        # EKB 经验检索（修复⑤：EKB 每轮写入却无人读——ctx.experience_items
        # 无生产方恒空，orchestrator 的 [经验] 注入位与归档永远吃不到它。
        # 此处填充死字段，归档/注入/统计三处消费方随之激活）
        self._retrieve_ekb_experience(ctx)

        # 上下文构建（委托给 ContextOrchestrator）
        # 从 metadata 中提取语音上下文和调用方对话历史
        voice_context = None
        caller_history = None
        if ctx.metadata and isinstance(ctx.metadata, dict):
            voice_context = ctx.metadata.get(VOICE_CONTEXT_KEY)
            caller_history = ctx.metadata.get("history")

        # 优先使用调用方传入的完整对话历史（包含 user+assistant）
        if caller_history is not None:
            ctx.session_context = caller_history
            ctx.caller_provided_history = True

        logger.info(
            "[CHAT_TRACE] session_context msgs=%d, user_input=%s",
            len(ctx.session_context) if ctx.session_context else 0,
            ctx.user_input[:50],
        )

        # P0#5：本轮注册表 = 本轮检索证据集。
        # build_context 注入时把 memory_id/knowledge_id 换成 m1/k1 句柄；
        # 回复解码只承认本轮句柄，历史回放/模型伪造的引用被剥离。
        try:
            from neurova.memory.citation import CitationRegistry

            _cit_reg = CitationRegistry()
            for _mem in ctx.relevant_memories or []:
                _cit_reg.register(_mem)
            ctx.citation_registry = _cit_reg
        except Exception:  # noqa: BLE001 - citation 基建故障退回旧全 id 格式
            ctx.citation_registry = None

        # W4 同名多口径：on 档把歧义载荷翻成一段模型面向的受控指引，挂在注入块首；
        # shadow 只留 metadata（上面已落到 ctx.metadata），不碰提示词。
        retrievalGuidance = self._mergeHookGuidance(ctx, self._ambiguityGuidance(ctx))

        # P0-2：Agent Loadout —— 仅注入调用方 ACL 允许的绑定资产；故障 fail-soft 为空。
        loadoutBlocks = []
        try:
            from neurova.core.identity_context import get_request_user_id
            from neurova.core.memory_asset_store import resolveLoadoutBlocksForTurn
            from neurova.core.tenant_scope import resolve_tenant

            _meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}
            _cfg = getattr(getattr(self, "_agent", None), "config", None)
            _agentId = str(getattr(_cfg, "agent_id", "") or getattr(getattr(self, "_agent", None), "agent_id", "") or "default")
            _userId = str(get_request_user_id() or _meta.get("user_id") or getattr(_cfg, "owner_user_id", "") or "")
            _tenantId = resolve_tenant(_meta)
            _role = str(_meta.get("role") or "")
            loadoutBlocks = resolveLoadoutBlocksForTurn(_agentId, _userId, _tenantId, role=_role)
        except Exception as _loadoutErr:  # noqa: BLE001 - 资产注入是增强面，故障不中断主对话
            logger.debug("记忆资产 loadout 注入解析跳过: %s", _loadoutErr)

        ctx.context = await self.context_orchestrator.build_context(
            user_input=ctx.user_input,
            tool_memory_result=ctx.tool_memory_result,
            auto_execute_result=ctx.auto_execute_result,
            tool_decision=ctx.tool_decision,
            experience_items=[item for item in ctx.experience_items if item.get("source") != "growth_lesson"],
            relevant_memories=ctx.relevant_memories,
            crystallized_patterns=ctx.crystallized_patterns,
            session_context=ctx.session_context,
            voice_context=voice_context,
            citation_registry=ctx.citation_registry,
            chat_collab=_scopeCtx["collab"],
            chat_room_id=_scopeCtx["room_id"],
            chat_channel_group=_scopeCtx["channel_group"],
            chat_channel=_scopeCtx["channel"],
            chat_group_id=_scopeCtx["chat_id"],
            retrieval_guidance=retrievalGuidance,
            # P1-6c：/replay 重放悬空轮时钉住账本字节级视图（不重新推导信封）
            pinned_view=(
                ctx.metadata.get("replay_pinned_view")
                if isinstance(ctx.metadata, dict) and ctx.metadata.get("replay")
                else None
            ),
            loadout_blocks=loadoutBlocks,
        )

        if ctx.system_prompt:
            applyExtraSystemPrompt(ctx.context, ctx.system_prompt)

        # Private guidance is turn-local, never archived into the shared experience pool.
        for item in ctx.experience_items:
            if item.get("source") == "growth_lesson":
                ctx.context.insert(max(0, len(ctx.context) - 1), {"role": "user", "content": item["content"]})
                item["status"] = "injected"

        # P2-4：环境指纹增量——会话内
        # workspace/model/平台变化时向当轮上下文追加一条增量提示；
        # 未变化零注入（环境全量仍由 system 段承载）
        try:
            from neurova.context.env_delta import (
                compute_env_fingerprint,
                get_env_delta_tracker,
            )

            _cfg = getattr(self._agent, "config", None)
            _note = get_env_delta_tracker().note(
                str(ctx.session_id or ""),
                compute_env_fingerprint(
                    str(getattr(_cfg, "workspace_path", "") or ""),
                    str(getattr(_cfg, "llm_model", "") or ""),
                ),
            )
            if _note and isinstance(ctx.context, list) and ctx.context:
                ctx.context.append({"role": "system", "content": _note})
        except Exception:  # noqa: BLE001 - 增量提示失败不影响主链路
            logger.debug("环境增量注入失败(忽略)", exc_info=True)

    def _ambiguityGuidance(self, ctx: "ChatContext") -> Optional[str]:
        """W4：on 档把歧义载荷翻成注入块首的受控指引；shadow/off 一律 None。

        shadow 的语义是"只写读数、提示词逐字不变"，所以门开在**这里**而不是
        渲染侧——渲染侧再判一次就会让 shadow 与 on 两档各有一条判据。
        """
        payload = (
            (ctx.metadata or {}).get("knowledge_ambiguity")
            if isinstance(ctx.metadata, dict)
            else None
        )
        if not payload:
            return None
        try:
            from neurova.knowledge.ambiguity_clarification import (
                ambiguityMode,
                renderAmbiguityGuidance,
            )

            return renderAmbiguityGuidance(payload) if ambiguityMode() == "on" else None
        except Exception as exc:  # noqa: BLE001 - 指引生成失败不阻断上下文构建
            logger.debug("歧义澄清指引生成跳过: %s", exc)
            return None

    def _standingAnswerMemoriesForTurn(
        self, ctx: ChatContext, chat_scope: str,
    ) -> Optional[List[Dict[str, Any]]]:
        """C3/C4 消费面：主聊天轮的常驻答案读取（唯一入口在 standing_answers）。

        返回命中列表；未命中/门 off/无 manager/读失败一律 None（调用方回落检索链）。
        """
        try:
            manager = getattr(self._agent, "memory_manager", None)
            if manager is None:
                return None
            from neurova.cognitive_layers.memory_layer.standing_answers import (
                standingAnswerMemories,
            )

            return standingAnswerMemories(manager, ctx.user_input, chat_scope=chat_scope)
        except Exception as exc:  # noqa: BLE001 - 常驻答案读取失败不阻断聊天检索
            logger.debug("常驻答案读取跳过（回落检索链）: %s", exc)
            return None

    async def _retrieve_memories(self, ctx: ChatContext, scopeCtx: Dict[str, Any]):
        """统一检索（使用 MemoryRetrievalChain 深度模块）

        `scopeCtx` 由调用方单点解析（`_step_retrieve_and_build_context`）——这里不再自己算一遍：
        两处各算各的，一处漏掉就是本轮"检索按 A 作用域、编排按 B 作用域"的分叉。
        """
        # Bug C-2 修复：ChatContext 无 user_id 字段，应从 metadata 取值
        # 对比同文件 line 283 正确写法: (ctx.metadata or {}).get("user_id", "anonymous")
        user_id = (ctx.metadata or {}).get("user_id", "anonymous")

        # C3/C4：常驻答案短路——命中时零 MemoryRetrievalChain 检索（DB read 形态）。
        # 作用域标签与写侧同源（scope_tag_for_turn）；fail-soft：任何异常回落检索链。
        from neurova.collaboration.memory_scope import scope_tag_for_turn

        standing_rows = self._standingAnswerMemoriesForTurn(
            ctx, scope_tag_for_turn(**scopeCtx),
        )
        if standing_rows is not None:
            from neurova.cognitive_layers.memory_layer.freshness import (
                applyRetractionToMemories,
            )

            standing_rows, retraction_trace = applyRetractionToMemories(standing_rows)
            ctx.relevant_memories = standing_rows
            if isinstance(ctx.metadata, dict):
                ctx.metadata["retrieval_hits"] = len(standing_rows)
                ctx.metadata["retrieval_quality"] = 1.0
                ctx.metadata["retrieval_source"] = "standing_answer"
                ctx.metadata["retraction_trace"] = retraction_trace
            logger.info(
                "Memory retrieval completed: source=standing_answer, memories=%d",
                len(standing_rows),
            )
            return

        # 创建检索上下文
        retrieval_context = RetrievalContext(
            query=ctx.user_input,
            limit=10,
            user_id=user_id,
            # P1-10 残留实装：第 2 层身份形参透传（渠道路径的 memory_scope；
            # API 路径缺省走 ContextVar 唯一通道）
            neuser_id=((ctx.metadata or {}).get("memory_scope") or {}).get("neuser_id"),
            session_id=ctx.session_id,
            strategy=RetrievalStrategy.CHAIN,  # 责任链策略（按优先级降级）
            min_quality=0.3,  # 最低质量要求
            metadata=self._retrievalMetadata(ctx),
        )

        # 使用 MemoryRetrievalChain 执行检索
        result = await self.memory_retrieval_chain.retrieve(retrieval_context)

        # 批次 4（RAG 演进 B5）：Adaptive Retrieval——首查低质时改写 query 二次检索
        # 开关默认关闭（ctx.metadata["adaptive_retrieval_enabled"] 或
        # 环境变量 NEUROVA_ADAPTIVE_RETRIEVAL）；任何异常保留首查结果
        if _adaptive_retrieval_enabled(self._agent, ctx):
            result = await self._adaptive_second_retrieval(ctx, result, user_id)

        # D3（P2）Active Memory 升级车道：确定性判据（回溯型提问 + 首查无强命中）
        # 才花一次阻塞深检索——普通回复保持快路径。env 门控默认关。
        if _active_memory_enabled():
            result = await self._active_memory_escalation(ctx, result, user_id)

        # 提取记忆内容（按会话作用域隔离：单聊只见 direct；群聊见 direct + 本群，群群互不可见）
        from neurova.collaboration.memory_scope import filter_memories_by_scope
        from neurova.cognitive_layers.memory_layer.freshness import (
            applyRetractionToMemories,
        )

        scoped_memories = filter_memories_by_scope(result.memories, **scopeCtx)
        ctx.relevant_memories, retraction_trace = applyRetractionToMemories(scoped_memories)
        if isinstance(ctx.metadata, dict):
            ctx.metadata["retrieval_hits"] = len(ctx.relevant_memories)
            ctx.metadata["retrieval_quality"] = float(result.quality or 0.0)
            ctx.metadata["retraction_trace"] = retraction_trace
            # W4 歧义载荷随检索结果上抛一层，供本步之后的上下文组装取用（shadow 只落读数）
            ambiguityPayload = (getattr(result, "metadata", None) or {}).get("ambiguity")
            if ambiguityPayload:
                ctx.metadata["knowledge_ambiguity"] = ambiguityPayload
        self._recordKnowledgeLineage(ctx, result)
        self._recordKnowledgeCostInputs(ctx)

        # 记录检索统计
        logger.info(
            f"Memory retrieval completed: source={result.source}, quality={result.quality_level.value}, memories={len(result.memories)}"
        )

        # 记录到追踪系统
        if ctx.reasoning_trace_id and self.trace_manager:
            self.trace_manager.add_step(
                ctx.reasoning_trace_id,
                "retrieve",
                ctx.user_input,
                f"找到 {len(ctx.relevant_memories)} 条记忆 (质量: {result.quality_level.value})",
            )

    async def _active_memory_escalation(self, ctx: ChatContext, first_result, user_id: str):
        """D3 升级车道：回溯型提问 + 确定性检索无强命中 → 一次阻塞深检索。

        深检索 = 放宽质量门槛（min_quality=0.0）+ 大 limit 的全链重跑，
        结果与首查合并去重。任何异常保留首查结果，绝不阻塞回复路径。
        """
        from dataclasses import replace as _dc_replace

        from neurova.agent.memory_retrieval_chain import should_need_more_context

        try:
            if not should_need_more_context(first_result, min_quality=0.35):
                return first_result
            if not _is_past_seeking(ctx.user_input or ""):
                return first_result

            deep = await self.memory_retrieval_chain.retrieve(
                RetrievalContext(
                    query=ctx.user_input,
                    limit=15,
                    user_id=user_id,
                    session_id=ctx.session_id,
                    strategy=RetrievalStrategy.CHAIN,
                    min_quality=0.0,
                    metadata=self._retrievalMetadata(ctx, active_memory_escalation=True),
                )
            )
            merged = list(first_result.memories)
            seen = {self._memory_key(m) for m in merged}
            added = 0
            for m in deep.memories:
                key = self._memory_key(m)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(m)
                added += 1
            if not added:
                return first_result
            first_q = float(first_result.quality or 0.0)
            deep_q = float(deep.quality or 0.0)
            best_quality = max(first_q, deep_q)
            best_level = (
                first_result.quality_level if first_q >= deep_q else deep.quality_level
            )
            logger.info(
                "[ActiveMemory 升级] 深检索补充 %s 条记忆 (quality=%.2f)", added, best_quality
            )
            return _dc_replace(
                first_result, memories=merged, quality=best_quality, quality_level=best_level
            )
        except Exception as e:
            logger.debug("Active Memory 升级跳过: %s", e)
            return first_result

    async def _adaptive_second_retrieval(self, ctx: ChatContext, first_result, user_id: str):
        """Adaptive Retrieval 二次检索（批次 4 + 遗留修复 ③ Query Planning）。

        首查低质（should_need_more_context）→ LLM 拆解 2-3 个子问题 →
        逐个检索 → 合并去重；拆解失败退化为单查询改写（原批次 4 行为）。
        任何异常返回首查结果，不阻断主流程。
        """
        from dataclasses import replace

        from neurova.agent.memory_retrieval_chain import should_need_more_context

        try:
            if not should_need_more_context(first_result):
                return first_result

            # Query Planning：优先拆解子问题；失败退化单查询改写
            sub_queries = await self._decompose_query(ctx.user_input)
            if not sub_queries:
                rewritten = await self._rewrite_query(ctx.user_input)
                if not rewritten or rewritten.strip() == ctx.user_input.strip():
                    return first_result
                sub_queries = [rewritten]
            sub_queries = sub_queries[:3]

            merged = list(first_result.memories)
            seen = {self._memory_key(m) for m in merged}
            best_quality = first_result.quality
            best_level = first_result.quality_level
            for sq in sub_queries:
                second = await self.memory_retrieval_chain.retrieve(
                    RetrievalContext(
                        query=sq,
                        limit=10,
                        user_id=user_id,
                        session_id=ctx.session_id,
                        strategy=RetrievalStrategy.CHAIN,
                        min_quality=0.3,
                        metadata=self._retrievalMetadata(ctx, adaptive=True),
                    )
                )
                for m in second.memories:
                    key = self._memory_key(m)
                    if key in seen:
                        continue
                    seen.add(key)
                    merged.append(m)
                if second.quality >= best_quality:
                    best_quality = second.quality
                    best_level = second.quality_level

            logger.info(
                "[ADAPTIVE_RAG] 子问题 %s 合并 %d 条 (best quality=%.2f)",
                sub_queries, len(merged), best_quality,
            )
            return replace(
                first_result,
                memories=merged,
                source=first_result.source + "+adaptive",
                quality=best_quality,
                quality_level=best_level,
                metadata={"adaptive_sub_queries": sub_queries},
            )
        except Exception as exc:  # noqa: BLE001 - 自适应失败不阻断主流程
            logger.warning("[ADAPTIVE_RAG] 二次检索失败，保留首查结果: %s", exc)
            return first_result

    @staticmethod
    def _memory_key(m: Any) -> str:
        """记忆去重键：memory_id > id > content 前 200 字符。"""
        if isinstance(m, dict):
            return str(m.get("memory_id") or m.get("id") or m.get("content", ""))[:200]
        return str(m)[:200]

    async def _decompose_query(self, query: str) -> List[str]:
        """Query Planning：LLM 把复杂问题拆成 2-3 个可检索子问题；失败返回 []。

        单源：拆题 prompt 与解析住在 `neurova.agent.memory_probe.decomposeQuery`
        （M4 tool-first 探针复用同一份）；此处只做委托，不复制第二份 prompt。
        """
        from neurova.agent.memory_probe import decomposeQuery

        llm = getattr(self._agent, "llm_client", None)
        return await decomposeQuery(llm, query)

    async def _rewrite_query(self, query: str) -> str:
        """用 LLM 把原查询改写成更利于检索的形式；失败返回原查询。"""
        llm = getattr(self._agent, "llm_client", None)
        if llm is None:
            return query
        prompt = (
            "把下面的用户问题改写成一句适合向量/关键词检索的查询（只输出改写后的查询本身，"
            "不要解释、不要引号）。保留关键实体与时间限定。\n问题：" + query
        )
        resp = await llm.chat([{"role": "user", "content": prompt}])
        return (getattr(resp, "content", "") or "").strip().strip('"').strip("'")
