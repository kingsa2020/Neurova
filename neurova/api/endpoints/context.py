from __future__ import annotations

"""
上下文系统接口 - Context Endpoint

提供以下API:
1. 构建上下文 (POST /api/v1/context/build)
2. 获取上下文统计 (GET /api/v1/context/stats)
3. 获取上下文预览 (GET /api/v1/context/{context_id}/preview)
4. 注入反思日志 (GET /api/v1/context/inject/reflection)
5. 注入记忆 (GET /api/v1/context/inject/memories)
6. 注入高温记忆 (GET /api/v1/context/inject/hot)
7. 压缩上下文 (POST /api/v1/context/{context_id}/compress)
8. 会话结构体检 (GET /api/v1/context/diagnose/structure，P0-3 轴9，只读)
"""

from neurova.core.logger import get_logger
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field

from neurova.api.agent_access import requireAgentOwner
from neurova.api.auth import get_current_user
from neurova.context_pool import ContextInput, ContextSource

logger = get_logger(__name__)

router = APIRouter()


class BuildContextRequest(BaseModel):
    """构建上下文请求"""

    agent_id: str = Field(default="default", description="Agent ID")
    user_input: str = Field(default="", description="用户输入")
    session_id: Optional[str] = Field(default=None, description="会话 ID")
    max_tokens: int = Field(default=16000, description="最大 token 数")
    include_reflection: bool = Field(default=True, description="包含反思日志")
    include_memories: bool = Field(default=True, description="包含记忆")
    include_constitution: bool = Field(default=True, description="包含宪法规则")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="附加元数据")


class BuildContextResponse(BaseModel):
    """构建上下文响应"""

    context_id: str
    content: str
    token_count: int
    sources: List[str]
    build_time: float
    # HS-28：降级分支检索失败等显式原因（正常路径为 None，不吞故障）
    degraded_reason: Optional[str] = None


class ContextCompressionSettings(BaseModel):
    """S6/S15 压缩纪律参数读数（设置页压缩参数展示的数据源）。

    全部从 context_pool / swarm 的具名常量直读——单一事实源，此处不定义数值。
    """

    triggerRatio: float = 0.85
    softTargetTokens: int = 0
    cooldownSteps: List[int] = Field(default_factory=list)


class ContextCompactionCooldown(BaseModel):
    """会话级压缩冷却运行态（时间线重建，与管线同一事实源）。"""

    cooling: bool = False
    consecutiveFailures: int = 0
    remainingSeconds: float = 0


class ContextStats(BaseModel):
    """上下文池统计（P2-7 收口：字段全部来自池的真实读数，不再有恒零假位）"""

    pools: int = 0
    total_contexts: int = 0
    average_resident: float = 0
    archived_total: int = 0
    ledger_rows: int = 0
    indexed_entries: int = 0
    # B13（对照改进项）：取水质量读数（各池抽屉累计计数求和）
    drawer: Optional[Dict[str, Any]] = None
    # B12（对照改进项）：语义判重读数（各池累计计数求和；台账规模求和）
    dedup: Optional[Dict[str, Any]] = None
    # S6/S15：压缩纪律参数（具名常量直读，设置页展示数据源）
    compression: Optional[ContextCompressionSettings] = None
    # S15：会话级压缩冷却运行态（仅 agent_id+session_id 同供时返回）
    cooldown: Optional[ContextCompactionCooldown] = None


class ContextCompositionResponse(BaseModel):
    """上下文组成实测（聊天页悬停面板数据源）"""

    agent_id: str
    measured_at: float
    elapsed_ms: float
    context_window: Optional[int] = None
    total_tokens: int = 0
    messages: Dict[str, Any] = Field(default_factory=dict)
    tools: Dict[str, Any] = Field(default_factory=dict)
    cache_hit_rate: Optional[float] = None
    cache_source: str = "none"


class ContextPreview(BaseModel):
    """上下文预览"""

    context_id: str
    content: str
    token_count: int
    sources: List[str]


# P2-1（全库断点审计 2026-11-12）：已构建上下文的进程内登记（有界，淘汰最旧）。
# /{context_id}/preview 与 /{context_id}/compress 此前是 TODO 桩——根因是构建
# 产物从未按 id 落册，两个端点无物可查。
_BUILT_CONTEXTS_MAX = 50
_built_contexts: Dict[str, Dict[str, Any]] = {}


def _store_built_context(
    context_id: str,
    content: str,
    token_count: int,
    sources: List[str],
    agent_id: str = "",
    session_id: Optional[str] = None,
    user_id: str = "",
) -> None:
    _built_contexts[context_id] = {
        "content": content,
        "token_count": int(token_count),
        "sources": list(sources or []),
        "agent_id": agent_id,
        "session_id": session_id,
        "user_id": str(user_id or ""),
        "created_at": time.time(),
    }
    while len(_built_contexts) > _BUILT_CONTEXTS_MAX:
        oldest = min(_built_contexts, key=lambda k: _built_contexts[k]["created_at"])
        _built_contexts.pop(oldest, None)


from neurova.api.deps import get_request_id as _get_request_id


def _requireContextAgentAccess(agent_id: str, current_user: Dict[str, Any], action: str) -> str:
    """A11-02 / N-16-01：context 端点统一按 agent 属主门单源鉴权。

    admin 全量 / 非 admin 仅属主 / 无主仅 admin；缺省 agent_id 按当前默认
    agent 解析（不把空串当无主绕过）。返回解析后的 agent_id。
    """
    resolved = str(agent_id or "").strip()
    if not resolved:
        from neurova.api.endpoints import defaultAgentId

        resolved = defaultAgentId()
    requireAgentOwner(resolved, current_user, action=action)
    return resolved


def _requireBuiltContextAccess(entry: Dict[str, Any], current_user: Dict[str, Any]) -> None:
    """构建产物按创建者归属（非属主/admin 按不存在处理）。"""
    owner = str(entry.get("user_id") or "")
    role = str((current_user or {}).get("role") or "user")
    caller = str((current_user or {}).get("user_id") or "")
    if owner and role != "admin" and caller != owner:
        raise HTTPException(status_code=404, detail="Context not found")


def _get_agent(agent_id: str = ""):
    """获取 Agent 实例"""
    from neurova.api.endpoints import get_agent_instance

    return get_agent_instance(agent_id)


def _get_context_builder(user_id: str = None, agent_id: str = None, session_id: str = None):
    """取该身份下的上下文池（隔离版本）。

    改前每次请求都 `ContextPool(...)` 新建：与 Agent 的池完全隔离，写入即丢
    （审计 P2-3）。现在按身份**取同一个池**：

    1. Agent 已有编排器池 → 直接返回它（这才是对话主链真正在用的池）；
    2. 否则按 (user, agent, session) 在注册表里取；取不到才创建**并登记**——
       登记这一步是根因所在：不登记，同一身份的下一次请求又会拿到新池。

    池身份是隔离契约的一部分，故参数缺省仍落显式默认值（不静默丢弃隔离维度）。
    """
    try:
        from neurova.context_pool import ContextPool, get_context_pool
        from neurova.context_pool_registry import get_registry

        if user_id is None or agent_id is None:
            logger.warning("ContextPool requires user_id and agent_id for isolation. Using default values.")
            user_id = user_id or "default_user"
            agent_id = agent_id or "default_agent"

        agent = _get_agent(agent_id)
        orchestrator = getattr(agent, "context_orchestrator", None) if agent is not None else None
        agent_pool = getattr(orchestrator, "context_pool", None) if orchestrator is not None else None
        if agent_pool is not None:
            # N-16-01：属主比对——不能把已载 agent 的编排器池无条件返回给
            # 任意登录用户（此前调用方 user_id 与池属主不比对，跨用户读工作区）。
            pool_user = str(getattr(agent_pool, "user_id", "") or "")
            if not pool_user or pool_user == str(user_id or ""):
                get_registry().adopt(agent_pool)
                return agent_pool
            logger.warning(
                "上下文池属主不匹配，拒绝返回 agent 池 agent_id=%s caller=%s pool_user=%s",
                agent_id, user_id, pool_user,
            )

        existing = get_context_pool(user_id=user_id, agent_id=agent_id, session_id=session_id)
        if existing is not None:
            return existing

        pool = ContextPool(user_id=user_id, agent_id=agent_id, session_id=session_id)
        get_registry().adopt(pool)
        return pool
    except Exception as e:
        logger.warning("ContextPool not available: %s", e)
        return None



def _count_tokens(text: str) -> int:
    """全仓唯一的 token 计数入口（判据与展示同源，T-01）。

    端点不另写一份计数：`context/token_estimator` 是尺子的唯一事实源，
    `composition` 面板与全部预算判据都走它。就地近似（`len//4`、`len*1.5`、
    `len(split())`）一律不允许——那是第二把尺子，会让"该压缩时不压缩"。
    """
    from neurova.context.token_estimator import estimate_tokens

    return estimate_tokens(text)


def _resolveAgentInjector(agent: Any):
    """HS-28：从真装配单源定位 UnifiedContextInjector。

    真实 Agent 的注入器挂在 ``agent.context_builder._unified_injector``
    （``orchestrator_runtime.init_context_system`` 装配），历史/假体还可能给
    ``agent.unified_injector`` 或 ``agent.context_orchestrator._unifiedInjector``。
    只认 ``UnifiedContextInjector`` 实例——MagicMock 假体的任意属性不得被当成注入器。
    """
    from neurova.context.injector import UnifiedContextInjector

    candidates: List[Any] = []
    builder = getattr(agent, "context_builder", None)
    if builder is not None:
        candidates.append(getattr(builder, "_unified_injector", None))
    candidates.append(getattr(agent, "unified_injector", None))
    orchestrator = getattr(agent, "context_orchestrator", None)
    if orchestrator is not None:
        candidates.append(getattr(orchestrator, "_unifiedInjector", None))
    for candidate in candidates:
        if isinstance(candidate, UnifiedContextInjector):
            return candidate
    return None


def _retrieveDegradedMemories(injector: Any, userInput: str, currentUser: Dict[str, Any]):
    """HS-28：降级分支按请求身份作用域取记忆（含常驻答案短路）。

    返回 ``(memories, degraded_reason)``：检索失败显式返回原因，不静默当 []。
    """
    from contextlib import nullcontext

    from neurova.core.turn_context import get_turn_chat_scope

    manager = getattr(injector, "_memory_manager", None)
    identity = currentUser if isinstance(currentUser, dict) else {}
    userId = str(identity.get("user_id") or identity.get("id") or "default")
    neuserId = str(identity.get("neuser_id") or identity.get("tenant_id") or userId)
    try:
        chatScope = str(get_turn_chat_scope() or "direct")
    except Exception:  # noqa: BLE001 - 作用域上下文缺席按 direct（injector 同默认）
        chatScope = "direct"
    scope = (
        manager.request_scope(neuser_id=neuserId, user_id=userId)
        if manager is not None and hasattr(manager, "request_scope")
        else nullcontext()
    )
    try:
        with scope:
            memories = injector.retrieve_memories(
                userInput, limit=10, chat_scope=chatScope, raise_on_error=True,
            )
        return list(memories or []), None
    except Exception as e:  # noqa: BLE001 - 诚实降级：显式返回原因
        logger.warning("降级分支记忆检索失败（显式降级）: %s", e)
        return [], f"memory_retrieval_failed: {type(e).__name__}: {e}"


def _formatInjectorResult(result: Any) -> str:
    if isinstance(result, list):
        messages = result
    elif isinstance(result, dict):
        messages = result.get("context") or []
        if not messages and isinstance(result.get("content"), str):
            return result["content"]
    else:
        messages = getattr(result, "context", None) or []
    return "\n".join(
        f"{m.get('role', 'unknown')}: {m.get('content', '')}" for m in (messages or [])
    )


async def _injectMemoriesIntoPool(
    pool: Any,
    agent_id: str,
    body: BuildContextRequest,
    current_user: Dict[str, Any],
):
    """HS-28/HS-30：ContextPool 正常分支按请求作用域注入记忆（与降级分支共用单源检索）。

    返回 ``(extra_sources, degraded_reason)``：无记忆/无注入器时零变动。
    """
    if not body.include_memories:
        return [], None
    agent = _get_agent(agent_id)
    injector = _resolveAgentInjector(agent) if agent is not None else None
    if injector is None:
        return [], None
    memories, degradedReason = _retrieveDegradedMemories(injector, body.user_input, current_user)
    extraSources: List[str] = []
    if memories:
        for mem in memories:
            content = str(mem.get("content") if isinstance(mem, dict) else mem or "").strip()
            if not content:
                continue
            rawMeta = mem.get("metadata") if isinstance(mem, dict) else None
            meta = dict(rawMeta) if isinstance(rawMeta, dict) else {}
            pool.add_context(ContextInput(source=ContextSource.MEMORY, content=content, metadata=meta))
        extraSources.append("memories")
        if any(isinstance(m, dict) and (m.get("metadata") or {}).get("standing_answer") for m in memories):
            extraSources.append("standing_answer")
    return extraSources, degradedReason


async def _buildDegradedContext(agent: Any, body: BuildContextRequest, current_user: Dict[str, Any], fallbackContent: str):
    """HS-28：降级分支统一走真装配单源（injector 含常驻答案）/ 旧 fake build_context。

    返回 ``(context_content, sources, degraded_reason)``。
    """
    injector = _resolveAgentInjector(agent)
    if injector is not None:
        memories: List[Dict[str, Any]] = []
        degradedReason: Optional[str] = None
        if body.include_memories:
            memories, degradedReason = _retrieveDegradedMemories(injector, body.user_input, current_user)
        result = injector.build_context(
            system_prompt=getattr(agent, "soul", "") or "",
            memories=memories,
            conversation_history=[],
            user_input=body.user_input,
            max_tokens=body.max_tokens,
            include_reflection_log=body.include_reflection,
        )
        sources = ["unified_injector"]
        if memories:
            sources.append("memories")
        return _formatInjectorResult(result), sources, degradedReason
    if hasattr(agent, "build_context"):
        result = await agent.build_context(user_input=body.user_input)
        if isinstance(result, list):
            return (
                "\n".join(f"{m.get('role', 'unknown')}: {m.get('content', '')}" for m in result),
                ["agent_build_context"],
                None,
            )
        if isinstance(result, dict):
            return result.get("content", ""), result.get("sources", []), None
        return str(result), ["agent_build_context"], None
    return fallbackContent, ["user_input"], None


@router.post("/build", response_model=BuildContextResponse)
async def build_context(
    request: Request,
    body: BuildContextRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """构建上下文（带用户隔离）"""
    _get_request_id(request)
    start_time = time.time()
    context_id = str(uuid.uuid4())

    try:
        # 从JWT获取用户ID，确保隔离
        user_id = current_user.get("user_id", "unknown")
        agent_id = _requireContextAgentAccess(body.agent_id, current_user, "构建上下文")
        session_id = body.session_id

        # 使用隔离的上下文构建器
        context_builder = _get_context_builder(user_id=user_id, agent_id=agent_id, session_id=session_id)
        poolSources: List[str] = []
        poolDegradedReason: Optional[str] = None

        if context_builder:
            # 使用 ContextPool 构建上下文
            try:
                # 添加用户输入到上下文池
                # 优先级由来源经池内阶梯派生（`context.pool_models.priorityForSource`）。
                # 改前此处写死 10 并注释「高优先级」——池内 60–100 才是高档，
                # 10 属最低档：注释与真值相反，且与编排器同一来源的 90 是两份口径。
                user_context = ContextInput(
                    content=body.user_input,
                    source=ContextSource.USER_INPUT,
                )
                context_builder.add_context(user_context)
                poolSources, poolDegradedReason = await _injectMemoriesIntoPool(
                    context_builder, agent_id, body, current_user,
                )

                # 构建上下文（使用默认模型名称）
                context_messages = context_builder.build_context_for_model("default")

                # 转换为字符串格式
                context_content = "\n".join(
                    f"{msg.get('role', 'unknown')}: {msg.get('content', '')}" for msg in context_messages
                )
                sources = [msg.get("source", "context_pool") for msg in context_messages]
                for extraSource in poolSources:
                    if extraSource not in sources:
                        sources.append(extraSource)

            except Exception as e:
                logger.warning("ContextPool failed, falling back: %s", e)
                # 降级到原有逻辑
                context_builder = None

        degraded_reason: Optional[str] = poolDegradedReason
        if not context_builder:
            # 降级：使用原有的 Agent 构建器
            agent = _get_agent(agent_id)
            if not agent:
                raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

            context_content, sources, degraded_reason = await _buildDegradedContext(
                agent, body, current_user,
                fallbackContent=f"User: {body.user_input}\n\nSystem: Processing request...",
            )

        token_count = _count_tokens(context_content)
        # P2-1：构建产物按 id 落册——preview/compress 由此有物可查
        _store_built_context(context_id, context_content, token_count, sources, agent_id, session_id, user_id=user_id)

        return BuildContextResponse(
            context_id=context_id,
            content=context_content,
            # 全仓唯一 token 尺子（T-01 契约）。改前这里是 `len(context_content.split())`
            # ——第二把尺子，且中文整句在空白分词下只算一个词（实测同一句 4 vs 15）。
            # 响应契约字段报假数不是"粗略"，而是与 composition 面板 / 判据不同源。
            token_count=token_count,
            sources=sources,
            build_time=time.time() - start_time,
            degraded_reason=degraded_reason,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Build context error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to build context: {str(e)}")


@router.post("/build/v2", response_model=BuildContextResponse)
async def build_context_v2(
    request: Request,
    body: BuildContextRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """构建上下文 V2（增强版，带用户隔离）"""
    _get_request_id(request)
    start_time = time.time()
    context_id = str(uuid.uuid4())

    try:
        # 从JWT获取用户ID，确保隔离
        user_id = current_user.get("user_id", "unknown")
        agent_id = _requireContextAgentAccess(body.agent_id, current_user, "构建上下文")
        session_id = body.session_id

        # 使用隔离的上下文构建器
        context_builder = _get_context_builder(user_id=user_id, agent_id=agent_id, session_id=session_id)
        poolSources: List[str] = []
        poolDegradedReason: Optional[str] = None

        if context_builder:
            # 使用 ContextPool 构建上下文
            try:
                # 添加用户输入到上下文池
                # 优先级由来源经池内阶梯派生（同 `/build`，单源见
                # `context.pool_models.priorityForSource`）。
                user_context = ContextInput(
                    content=body.user_input,
                    source=ContextSource.USER_INPUT,
                )
                context_builder.add_context(user_context)
                poolSources, poolDegradedReason = await _injectMemoriesIntoPool(
                    context_builder, agent_id, body, current_user,
                )

                # 构建上下文（使用默认模型名称）
                context_messages = context_builder.build_context_for_model("default")

                # 转换为字符串格式
                context_content = "\n".join(
                    f"{msg.get('role', 'unknown')}: {msg.get('content', '')}" for msg in context_messages
                )
                sources = [msg.get("source", "context_pool") for msg in context_messages]
                for extraSource in poolSources:
                    if extraSource not in sources:
                        sources.append(extraSource)

            except Exception as e:
                logger.warning("ContextPool failed, falling back: %s", e)
                # 降级到原有逻辑
                context_builder = None

        degraded_reason: Optional[str] = poolDegradedReason
        if not context_builder:
            # 降级：使用原有的 Agent 构建器
            agent = _get_agent(agent_id)
            if not agent:
                raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

            context_content, sources, degraded_reason = await _buildDegradedContext(
                agent, body, current_user,
                fallbackContent=f"User: {body.user_input}",
            )

        token_count = _count_tokens(context_content)
        # P2-1：同 /build，构建产物按 id 落册
        _store_built_context(context_id, context_content, token_count, sources, agent_id, session_id, user_id=user_id)

        return BuildContextResponse(
            context_id=context_id,
            content=context_content,
            # 同 `/build`：唯一尺子（单源见 `_count_tokens`）。
            token_count=token_count,
            sources=sources,
            build_time=time.time() - start_time,
            degraded_reason=degraded_reason,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Build context v2 error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to build context: {str(e)}")


@router.get("/stats", response_model=ContextStats)
async def get_context_stats(
    request: Request,
    agent_id: str = Query(default="", description="Agent ID（与 session_id 同供时附带该会话压缩冷却态）"),
    session_id: str = Query(default="", description="Session ID（与 agent_id 同供时附带该会话压缩冷却态）"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取上下文池真实统计（P2-7 收口：此前恒回全零 stub）。

    聚合 context pool 注册表中全部已登记池的保留读数
    （`ContextPool.get_retention_stats`，Issue #65 可观测面）。无池时
    `pools=0`、各计数 0——那是"当前确实没有池"的真值，不是伪造的零。

    S6/S15：响应恒带 `compression` 压缩纪律参数（具名常量直读，设置页
    展示数据源）；`agent_id`+`session_id` 同供时附带该会话 `cooldown`
    冷却运行态（时间线重建，与管线同一事实源，不另记账）。
    """
    from neurova.context_pool import (
        COMPACTION_FAILURE_COOLDOWN_STEPS,
        CONTEXT_COMPACT_TRIGGER_RATIO,
        rebuildCompactionCooldown,
    )
    from neurova.context_pool_registry import get_registry

    compression_settings = ContextCompressionSettings(
        triggerRatio=float(CONTEXT_COMPACT_TRIGGER_RATIO),
        softTargetTokens=_subagentSoftTargetTokens(),
        cooldownSteps=[int(s) for s in COMPACTION_FAILURE_COOLDOWN_STEPS],
    )
    if agent_id:
        agent_id = _requireContextAgentAccess(agent_id, current_user, "读取上下文统计")
    cooldown_state = _sessionCooldownState(agent_id, session_id)

    pools = get_registry().allPools()
    stats = []
    for pool in pools:
        try:
            stats.append(pool.get_retention_stats())
        except Exception:  # noqa: BLE001 - 单池读数失败不拖垮聚合
            logger.warning("context stats: 单池读数失败", exc_info=True)
    total_contexts = sum(int(s.get("resident_count") or 0) for s in stats)
    archived_total = sum(int(s.get("archived_total") or 0) for s in stats)
    ledger_rows = sum(int((s.get("ledger") or {}).get("rows") or 0) for s in stats)
    indexed_entries = sum(int((s.get("read_index") or {}).get("indexed_entries") or 0) for s in stats)
    # B13（对照改进项）：各池抽屉累计计数求和——键集固定（_READOUT_KEYS），
    # 单池缺键按 0 计，不因单池读数形状漂移而 500。
    drawer_keys = (
        "draws_total", "offered_total", "candidates_total", "threshold_pass_total",
        "threshold_miss_total", "injected_total", "injected_tokens_total", "degraded_total",
        "dynamic_floor_applied",
    )
    drawer_totals = {
        key: sum(int((s.get("drawer") or {}).get(key) or 0) for s in stats)
        for key in drawer_keys
    }
    # B12（对照改进项）：语义判重读数聚合（计数求和；开关取任一池开启）。
    dedup_keys = ("semantic_checks", "semantic_dedup_total", "restores", "restore_ledger_size")
    dedup_totals: Dict[str, Any] = {
        key: sum(int((s.get("dedup") or {}).get(key) or 0) for s in stats)
        for key in dedup_keys
    }
    dedup_totals["semantic_enabled"] = any(
        bool((s.get("dedup") or {}).get("semantic_enabled")) for s in stats
    )
    similarities = [
        float((s.get("dedup") or {}).get("last_similarity"))
        for s in stats
        if (s.get("dedup") or {}).get("last_similarity") is not None
    ]
    dedup_totals["last_similarity"] = max(similarities) if similarities else None
    return ContextStats(
        pools=len(stats),
        total_contexts=total_contexts,
        average_resident=round(total_contexts / len(stats), 2) if stats else 0,
        archived_total=archived_total,
        ledger_rows=ledger_rows,
        indexed_entries=indexed_entries,
        drawer=drawer_totals,
        dedup=dedup_totals,
        compression=compression_settings,
        cooldown=cooldown_state,
    )


def _subagentSoftTargetTokens() -> int:
    """S15 子代理上下文软目标（swarm 具名常量直读；惰性 import 防环）。"""
    try:
        from neurova.agent.swarm import SUBAGENT_CONTEXT_SOFT_TARGET_TOKENS

        return int(SUBAGENT_CONTEXT_SOFT_TARGET_TOKENS)
    except Exception:  # noqa: BLE001 - 常量读不到按 0（展示面不因依赖序失败）
        logger.warning("SUBAGENT_CONTEXT_SOFT_TARGET_TOKENS 读取失败", exc_info=True)
        return 0


def _sessionCooldownState(agent_id: str, session_id: str) -> Optional[ContextCompactionCooldown]:
    """S15 会话冷却运行态：时间线重建（事实源同管线），双参数齐供才查。

    重放窗口取管线同款 `_COOLDOWN_REPLAY_LIMIT`（单一事实源，不另定 100）；
    读失败按无冷却处理（fail-open，不拖垮 stats 聚合）。
    """
    if not agent_id or not session_id:
        return None
    try:
        from neurova.agent.chat_pipeline import _COOLDOWN_REPLAY_LIMIT
        from neurova.context_pool import rebuildCompactionCooldown
        from neurova.session_repository import get_session_repository as get_session_manager

        events = get_session_manager().read_timeline(
            agent_id, session_id, limit=_COOLDOWN_REPLAY_LIMIT,
        ) or []
        state = rebuildCompactionCooldown(events)
        return ContextCompactionCooldown(
            cooling=state.isCooling(),
            consecutiveFailures=int(state.consecutiveFailures),
            remainingSeconds=round(state.remainingSeconds(), 3),
        )
    except Exception:  # noqa: BLE001 - 冷却态读失败按无冷却
        logger.warning("context stats: 冷却态读取失败", exc_info=True)
        return None


@router.get("/workspace")
async def get_workspace_state(
    agent_id: str = Query(default="", description="Agent ID"),
    session_id: str = Query(default="", description="会话 ID（空=池当前会话）"),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """P2-A 只读稳定投影：池条目 → source/confidence/evidenceState/validAt。

    只读：不写池、不改淘汰、不替上下文编排做取舍；stable 段供编排消费，
    provisional 段与 conflicts 供澄清/补证。无已登记池时如实空。
    """
    from neurova.context.workspace_state import buildWorkspaceView

    userId = str(current_user.get("user_id") or "unknown")
    resolved_agent_id = _requireContextAgentAccess(agent_id, current_user, "读取工作区投影")
    pool = _get_context_builder(
        user_id=userId,
        agent_id=resolved_agent_id,
        session_id=session_id or None,
    )
    if pool is None:
        return {
            "code": 0,
            "message": "success",
            "data": {
                "entries": [], "stable": [], "provisional": [],
                "conflicts": [], "source": "context_pool", "readonly": True,
            },
        }
    view = buildWorkspaceView(
        pool, sessionId=session_id or "", limit=int(limit)
    )
    return {"code": 0, "message": "success", "data": view}


@router.get("/workspace/conflicts")
async def get_workspace_conflicts(
    session_id: str = Query(default="", description="会话 ID（空=全部）"),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """P2-A 工作区冲突台账（只读）：同键异内容的检测历史，不存原文。"""
    from neurova.context.workspace_conflicts import loadWorkspaceConflicts

    role = str((current_user or {}).get("role") or "user")
    if role != "admin":
        caller = str((current_user or {}).get("user_id") or "")
        if not session_id:
            raise HTTPException(status_code=403, detail="仅管理员可查看全量工作区冲突台账")
        # N-16-01：非 admin 只允许读自己会话的冲突——先查已登记池属主，
        # 再按会话反查 agent 走 requireAgentOwner 单源；无法确认归属 fail-closed。
        owned = False
        try:
            from neurova.context_pool_registry import get_registry

            for pool in get_registry().allPools():
                if (
                    str(getattr(pool, "session_id", "") or "") == str(session_id)
                    and str(getattr(pool, "user_id", "") or "") == caller
                ):
                    owned = True
                    break
        except Exception as exc:  # noqa: BLE001 - 注册表读失败继续走会话反查
            logger.debug("工作区冲突归属：注册表查询失败 %s", exc)
        if not owned:
            resolved_agent = ""
            try:
                from neurova.context.structure_doctor import _findAgentIdForSession
                from neurova.session_repository import get_session_repository as get_session_manager

                resolved_agent = _findAgentIdForSession(get_session_manager(), session_id)
            except Exception as exc:  # noqa: BLE001 - 反查失败 fail-closed
                logger.debug("工作区冲突归属：会话反查失败 %s", exc)
            if resolved_agent:
                requireAgentOwner(resolved_agent, current_user, action="查看工作区冲突")
            else:
                return {"code": 0, "message": "success",
                        "data": {"items": [], "count": 0}}

    rows = loadWorkspaceConflicts(
        sessionId=session_id or "", limit=int(limit)
    )
    return {"code": 0, "message": "success",
            "data": {"items": rows, "count": len(rows)}}


@router.get("/composition", response_model=ContextCompositionResponse)
async def get_context_composition(
    request: Request,
    agent_id: str = Query(default="default", description="Agent ID"),
    session_id: str = Query(default="", description="Session ID（提供时按会话隔离快照）"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取最近一轮 LLM 请求的上下文组成实测（消息分桶 + 工具分类 + 命中率）。

    数据来自 ChatPipeline._step_llm_call 挂点的真实测算（非估算 stub）；
    该 agent 尚未跑过任何一轮时返回 404——前端按"暂无数据"处理，不伪造。
    session_id 提供时优先读该会话自己的快照（聊天页环图按会话隔离，2026-09-08 bug2）。
    """
    from neurova.context.composition import estimate_composition_from_history, get_last_composition

    agent_id = _requireContextAgentAccess(agent_id, current_user, "读取上下文组成")
    comp = get_last_composition(agent_id or "default", session_id or None)
    if comp is None and session_id:
        # 该会话尚无实测快照（修复前创建的老会话）→ 用会话历史估算兜底。
        # 不回落 agent 级快照：那是别的会话的上下文，会造成"环图数据相同"。
        comp = estimate_composition_from_history(agent_id or "default", session_id)
    if comp is None:
        raise HTTPException(status_code=404, detail="No composition measured for this session yet")
    return ContextCompositionResponse(**comp)


@router.get("/budget")
async def get_context_budget(
    agent_id: str = Query(default="default", description="Agent ID"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取最近一次系统提示的常驻分段预算（N6，只读）。

    无实测记录返回 404——不伪造一份空报告；报告只测量、不改写 prompt。
    """
    from neurova.context.budget_report import getContextBudget

    agent_id = _requireContextAgentAccess(agent_id, current_user, "读取上下文预算")
    report = getContextBudget(agent_id or "default")
    if report is None:
        raise HTTPException(status_code=404, detail="No always-on budget measured for this agent yet")
    return report


@router.get("/diagnose/structure")
async def diagnose_context_structure(
    request: Request,
    session_id: str = Query(..., description="Session ID"),
    agent_id: str = Query(default="", description="Agent ID（缺省按会话文件/时间线反查）"),
    detail_limit: int = Query(default=50, ge=1, le=500, description="issue 明细条数上限（防爆炸）"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """会话上下文结构体检（P0-3 轴9，只读诊断）。

    对消息流、上下文池归档、会话时间线三路真实存储交叉核对，检出五类
    结构病：concurrent_fork / orphan_turn / stale_index / segment_split /
    lost_content。**只诊断不修补**——返回 issues 计数 + 明细（明细条数
    按 `detail_limit` 截断，总数不受影响）。查无此会话返回 404，不返回
    空报告冒充健康。
    """
    request_id = _get_request_id(request)
    resolved_agent = str(agent_id or "").strip()
    if resolved_agent:
        requireAgentOwner(resolved_agent, current_user, action="诊断上下文结构")
    try:
        from neurova.context.structure_doctor import diagnoseSession

        diagnosis = diagnoseSession(session_id, agent_id=agent_id or None)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Structure diagnosis error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to diagnose structure: {str(e)}")
    if not resolved_agent:
        diagnosis_agent = str(getattr(diagnosis, "agent_id", "") or "")
        if diagnosis_agent:
            # 未显式传 agent_id 时按会话反查结果适格后再验属主（不能绕过）
            requireAgentOwner(diagnosis_agent, current_user, action="诊断上下文结构")
    if not diagnosis.checked.get("session_found"):
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
    return {
        "code": 0,
        "message": "success",
        "data": diagnosis.to_dict(detailLimit=detail_limit),
        "request_id": request_id,
    }


@router.get("/{context_id}/preview", response_model=ContextPreview)
async def get_context_preview(
    request: Request,
    context_id: str = Path(..., description="上下文ID"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取上下文预览（P2-1 实装：读取 /build 登记的构建产物；未知 id 404）"""
    entry = _built_contexts.get(context_id)
    if not entry:
        raise HTTPException(
            status_code=404,
            detail=f"Context '{context_id}' not found（构建产物有界过期，请重新 /build 后再取）",
        )
    _requireBuiltContextAccess(entry, current_user)
    return ContextPreview(
        context_id=context_id,
        content=entry["content"],
        token_count=entry["token_count"],
        sources=entry["sources"],
    )


@router.post("/{context_id}/compress")
async def compress_context(
    request: Request,
    context_id: str = Path(..., description="上下文ID"),
    target_tokens: int = Query(default=4000, description="目标 token 数"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """压缩上下文（P2-1 实装：保留最近段落在目标 token 预算内，淘汰最旧段；
    压缩结果写回登记，后续 preview 读到的是压缩后版本）"""
    request_id = _get_request_id(request)
    entry = _built_contexts.get(context_id)
    if not entry:
        raise HTTPException(
            status_code=404,
            detail=f"Context '{context_id}' not found（构建产物有界过期，请重新 /build 后再压缩）",
        )
    _requireBuiltContextAccess(entry, current_user)
    if target_tokens <= 0:
        raise HTTPException(status_code=400, detail="target_tokens 必须为正数")

    try:
        content = entry["content"]
        original_tokens = entry["token_count"]
        segments = content.split("\n")

        # 保留最近的连续段落：从最新段向前累计，首个放不下的段起淘汰
        kept: List[str] = []
        used = 0
        for seg in reversed(segments):
            cost = _count_tokens(seg) + 1  # 换行符开销
            if used + cost > target_tokens:
                break
            kept.append(seg)
            used += cost
        kept.reverse()
        dropped = len(segments) - len(kept)

        compressed_content = "\n".join(kept)
        compressed_tokens = _count_tokens(compressed_content)

        entry["content"] = compressed_content
        entry["token_count"] = compressed_tokens

        return {
            "code": 0,
            "message": "Context compressed",
            "data": {
                "context_id": context_id,
                "target_tokens": target_tokens,
                "original_tokens": original_tokens,
                "compressed_tokens": compressed_tokens,
                "dropped_segments": dropped,
                "content": compressed_content,
            },
            "request_id": request_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Compress context error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to compress context: {str(e)}")


@router.get("/inject/reflection")
async def inject_reflection_log(
    request: Request,
    agent_id: str = Query(default="default", description="Agent ID"),
    limit: int = Query(default=10, ge=1, le=100, description="数量限制"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """注入反思日志到上下文"""
    request_id = _get_request_id(request)
    agent_id = _requireContextAgentAccess(agent_id, current_user, "读取反思日志")

    try:
        agent = _get_agent(agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

        # 获取反思日志
        reflection_logs = []
        if hasattr(agent, "growth_log_manager") and agent.growth_log_manager:
            # 根因修复: get_recent_logs 不存在（hasattr 守卫使其静默为空）
            # → read_logs 真实读取并序列化
            entries = agent.growth_log_manager.read_logs(limit=limit)
            reflection_logs = [e.to_dict() for e in entries]

        return {
            "code": 0,
            "message": "success",
            "data": {
                "reflection_logs": reflection_logs,
                "count": len(reflection_logs),
            },
            "request_id": request_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Inject reflection error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to inject reflection: {str(e)}")


@router.get("/inject/memories")
async def inject_memories(
    request: Request,
    agent_id: str = Query(default="default", description="Agent ID"),
    query: str = Query(default="", description="搜索查询"),
    limit: int = Query(default=10, ge=1, le=100, description="数量限制"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """注入相关记忆到上下文"""
    request_id = _get_request_id(request)
    agent_id = _requireContextAgentAccess(agent_id, current_user, "读取记忆")

    try:
        agent = _get_agent(agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

        # 搜索记忆（MemoryManager 真实接口：search_memories / get_hot_memories）
        memories = []
        if hasattr(agent, "memory_manager") and agent.memory_manager:
            if query:
                memories = agent.memory_manager.search_memories(query=query, limit=limit)
            else:
                memories = agent.memory_manager.get_hot_memories(limit=limit)

        return {
            "code": 0,
            "message": "success",
            "data": {
                "memories": memories,
                "count": len(memories),
            },
            "request_id": request_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Inject memories error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to inject memories: {str(e)}")


@router.get("/inject/hot")
async def inject_hot_memories(
    request: Request,
    agent_id: str = Query(default="default", description="Agent ID"),
    limit: int = Query(default=5, ge=1, le=50, description="数量限制"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """注入高温记忆到上下文"""
    request_id = _get_request_id(request)
    agent_id = _requireContextAgentAccess(agent_id, current_user, "读取高温记忆")

    try:
        agent = _get_agent(agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

        # 获取高温记忆
        hot_memories = []
        if hasattr(agent, "memory_manager") and agent.memory_manager:
            hot_memories = agent.memory_manager.get_hot_memories(limit=limit)

        return {
            "code": 0,
            "message": "success",
            "data": {
                "hot_memories": hot_memories,
                "count": len(hot_memories),
            },
            "request_id": request_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Inject hot memories error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to inject hot memories: {str(e)}")
