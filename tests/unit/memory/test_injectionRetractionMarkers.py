# -*- coding: utf-8 -*-
"""HS-29 召回/注入读面通用失效与反撤回标记红灯/守卫测试。

覆盖：
1. 单源 helper retractionStatusOf(memory)：覆盖 forgotten/superseded/deleted/
   invalid/stale/contested/active，优先级正确，提示受控且绝不泄露源正文；
2. 开关 NEUROVA_MEMORY_RETRACTION_MARK（默认 on，0 回退逐字节旧行为）与
   NEUROVA_MEMORY_RETRACTION_ACTION=drop 剔除模式；
3. 无失效/撤回记忆时各注入面输出逐字节不变、trace hits=0；
4. 全读面覆盖：UnifiedContextInjector、ContextBuilder（含 build_from_pool 与
   降级路径）、ContextOrchestrator（池路径+非池路径+历史池抽回，不破坏
   citation 句柄抽取，get_context_health()["retraction_markers"] 计数准确）、
   ChatRetrievalMixin._retrieve_memories（作用域隔离 + ctx.metadata["retraction_trace"]）；
5. 与 standing_answers._retractionStateForBasedOn 单源判定一致，且跨用户/跨作用域严格隔离。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from neurova.agent.chat_retrieval import ChatRetrievalMixin
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.models import LifecycleStage
from neurova.context.builder import ContextBuilder
from neurova.context.injector import UnifiedContextInjector
from neurova.context.orchestrator import ContextOrchestrator
from neurova.context_pool import ContextInput, ContextPool, ContextSource
from neurova.memory.citation import CitationRegistry, extract_citations


def _makeOrchestrator(
    *,
    use_pool: bool = True,
    with_injector: bool = True,
    memory_manager=None,
    pool: ContextPool | None = None,
) -> ContextOrchestrator:
    injector = (
        UnifiedContextInjector(memory_manager=memory_manager)
        if with_injector
        else None
    )
    builder = ContextBuilder(unified_injector=injector)
    agent = SimpleNamespace(
        agent_id="agent-hs29",
        config=SimpleNamespace(
            agent_id="agent-hs29",
            soul="你是测试助手",
            behavior_rules=[],
            max_context_tokens=16000,
            llm_model="test-model",
        ),
        soul="你是测试助手",
        memory_manager=memory_manager,
        context_builder=builder,
        unified_injector=injector,
        growth_log_manager=None,
        current_session_id="sess-hs29",
        conversation_history=[],
    )
    orch = ContextOrchestrator(
        agent_ref=agent,
        use_pool=use_pool,
    )
    if use_pool and pool is not None:
        orch.context_pool = pool
    if with_injector:
        orch._unifiedInjector = injector
    return orch


class _DummyChatRetriever(ChatRetrievalMixin):
    def __init__(self, memory_manager, retrieval_chain):
        self._agent = SimpleNamespace(
            agent_id="agent-hs29",
            memory_manager=memory_manager,
            config=SimpleNamespace(agent_id="agent-hs29"),
        )
        self.memory_retrieval_chain = retrieval_chain
        self.trace_manager = None

    def _recordKnowledgeLineage(self, ctx, result):
        return None

    def _recordKnowledgeCostInputs(self, ctx):
        return None


def test_retractionStatusOfCoversLifecycleFreshnessPriorityAndNoSourceLeak(monkeypatch):
    """单源 helper 覆盖撤回/取代/软删/失效/过时，优先级正确且不泄露源内容。"""
    from neurova.cognitive_layers.memory_layer.freshness import (
        RETRACTION_MARK_ENV,
        retractionMarkEnabled,
        retractionStatusOf,
    )

    monkeypatch.delenv(RETRACTION_MARK_ENV, raising=False)
    assert retractionMarkEnabled() is True

    active = retractionStatusOf({
        "id": "m-ok",
        "content": "发布流程先跑冒烟测试",
        "lifecycle_stage": LifecycleStage.ACTIVE,
        "metadata": {},
    })
    assert active["status"] == "active"
    assert active["retracted"] is False
    assert active["stale"] is False
    assert active["invalid"] is False
    assert active["marker"] == ""

    secretSource = "绝密源记忆正文_ALPHA_9981"
    forgotten = retractionStatusOf({
        "id": "m-forgot",
        "content": "旧接口地址为 10.0.0.1",
        "lifecycle_stage": "forgotten",
        "metadata": {
            "stale": True,
            "staleSource": secretSource,
            "memoryDiscipline": {
                "status": "superseded",
                "supersededBy": "m-new-secret",
                "supersededBasis": secretSource,
            },
        },
    })
    assert forgotten["status"] == "retracted"
    assert forgotten["retracted"] is True
    assert forgotten["reason"] == "superseded"
    assert forgotten["marker"]
    assert secretSource not in forgotten["marker"]
    assert "m-new-secret" not in forgotten["marker"]

    forgottenOnly = retractionStatusOf({
        "id": "m-forgot-2",
        "content": "旧部署脚本路径",
        "lifecycle_stage": LifecycleStage.FORGOTTEN,
        "metadata": {},
    })
    assert forgottenOnly["status"] == "retracted"
    assert forgottenOnly["reason"] == "forgotten"

    ingestSuperseded = retractionStatusOf({
        "id": "m-ingest-sup",
        "content": "旧配置值",
        "lifecycle_stage": "active",
        "metadata": {"superseded_by_ingest": "m-ingest-new"},
    })
    assert ingestSuperseded["status"] == "retracted"
    assert ingestSuperseded["reason"] == "superseded"

    invalid = retractionStatusOf({
        "id": "m-inv",
        "content": "服务端口为 8080",
        "lifecycle_stage": "active",
        "metadata": {
            "invalid": True,
            "stale": True,
            "invalidReason": secretSource,
        },
    })
    assert invalid["status"] == "invalid"
    assert invalid["invalid"] is True
    assert invalid["marker"]
    assert secretSource not in invalid["marker"]

    stale = retractionStatusOf({
        "id": "m-stale",
        "content": "每周三下午发版",
        "lifecycle_stage": "active",
        "metadata": {
            "freshness": {
                "stale": True,
                "staleReason": "newEvidence",
                "staleSource": secretSource,
            }
        },
    })
    assert stale["status"] == "stale"
    assert stale["stale"] is True
    assert stale["marker"]
    assert secretSource not in stale["marker"]


def test_activeMemoriesProduceIdenticalOutputAndZeroTraceHits(monkeypatch):
    """无失效/撤回记忆时，各注入面输出逐字节一致且 trace 命中数为 0。"""
    from neurova.cognitive_layers.memory_layer.freshness import RETRACTION_MARK_ENV

    memories = [
        {
            "id": "m-1",
            "content": "项目使用 Python 3.11 虚拟环境",
            "lifecycle_stage": "active",
            "category": "fact",
            "temperature": 70.0,
            "metadata": {},
        },
        {
            "id": "m-2",
            "content": "默认测试命令为 pytest",
            "lifecycle_stage": "active",
            "category": "fact",
            "temperature": 60.0,
            "metadata": {},
        },
    ]

    monkeypatch.setenv(RETRACTION_MARK_ENV, "1")
    injOn = UnifiedContextInjector(memory_manager=None)
    resOn = injOn.build_context("sys", memories, [], "怎么跑测试")
    healthOn = resOn.stats["retraction_markers"]
    assert healthOn["hits"] == 0
    assert healthOn["checked"] == 2

    monkeypatch.setenv(RETRACTION_MARK_ENV, "0")
    injOff = UnifiedContextInjector(memory_manager=None)
    resOff = injOff.build_context("sys", memories, [], "怎么跑测试")
    assert resOn.context == resOff.context


def test_injectorAndBuilderMarkRetractedStaleAndSupportDropAndSwitchOff(monkeypatch):
    """UnifiedContextInjector 与 ContextBuilder（含降级与 build_from_pool）支持标注/剔除/关闸。"""
    from neurova.cognitive_layers.memory_layer.freshness import (
        RETRACTION_ACTION_ENV,
        RETRACTION_MARK_ENV,
    )

    memories = [
        {
            "id": "m-live",
            "content": "发版负责人是张三",
            "lifecycle_stage": "active",
            "category": "fact",
            "temperature": 70.0,
            "metadata": {},
        },
        {
            "id": "m-sup",
            "content": "发版负责人是李四",
            "lifecycle_stage": "active",
            "category": "fact",
            "temperature": 65.0,
            "metadata": {
                "memoryDiscipline": {
                    "status": "superseded",
                    "supersededBy": "m-live",
                    "supersededBasis": "绝密替代理由XYZ",
                }
            },
        },
        {
            "id": "m-stale",
            "content": "发版窗口定在周五晚上",
            "lifecycle_stage": "active",
            "category": "fact",
            "temperature": 60.0,
            "metadata": {"stale": True, "staleReason": "newEvidence"},
        },
    ]

    # 默认 mark 模式：均保留且附显式受控标记，不泄露源内容
    monkeypatch.setenv(RETRACTION_MARK_ENV, "1")
    monkeypatch.delenv(RETRACTION_ACTION_ENV, raising=False)
    injector = UnifiedContextInjector(memory_manager=None)
    marked = injector.build_context("sys", memories, [], "发版负责人是谁")
    userBlob = marked.context[-1]["content"]
    assert "[状态提示：" in userBlob
    assert "取代" in userBlob
    assert "过时" in userBlob
    assert "绝密替代理由XYZ" not in userBlob
    assert marked.stats["retraction_markers"]["hits"] == 2
    assert marked.stats["retraction_markers"]["retracted"] == 1
    assert marked.stats["retraction_markers"]["stale"] == 1

    # 关闸 0：回退逐字节旧行为（无任何 [状态提示：]）
    monkeypatch.setenv(RETRACTION_MARK_ENV, "0")
    unmarked = injector.build_context("sys", memories, [], "发版负责人是谁")
    assert "[状态提示：" not in unmarked.context[-1]["content"]
    assert unmarked.stats["retraction_markers"]["hits"] == 0

    # drop 模式：剔除已撤回条目，不注入到上下文
    monkeypatch.setenv(RETRACTION_MARK_ENV, "1")
    monkeypatch.setenv(RETRACTION_ACTION_ENV, "drop")
    dropped = injector.build_context("sys", memories, [], "发版负责人是谁")
    droppedUser = dropped.context[-1]["content"]
    assert "发版负责人是张三" in droppedUser
    assert "发版负责人是李四" not in droppedUser
    assert dropped.stats["retraction_markers"]["dropped"] == 1
    assert dropped.stats["retraction_markers"]["hits"] == 2

    # ContextBuilder.build_from_pool 保留 metadata 并透传标记（有 injector 与降级路径均生效）
    monkeypatch.setenv(RETRACTION_MARK_ENV, "1")
    monkeypatch.delenv(RETRACTION_ACTION_ENV, raising=False)
    pool = [
        ContextInput(source=ContextSource.SYSTEM_INSTRUCTION, content="sys"),
        ContextInput(source=ContextSource.USER_INPUT, content="发版负责人是谁"),
        ContextInput(
            source=ContextSource.MEMORY,
            content="旧版发版负责人是王五",
            metadata={
                "lifecycle_stage": "forgotten",
                "temperature": 50,
                "category": "fact",
            },
        ),
    ]
    builderWithInj = ContextBuilder(unified_injector=injector)
    ctxFromPool = builderWithInj.build_from_pool(pool, user_input="发版负责人是谁")
    assert "遗忘" in ctxFromPool[-1]["content"] or "软删除" in ctxFromPool[-1]["content"]

    builderFallback = ContextBuilder(unified_injector=None)
    ctxFallback = builderFallback.build_from_pool(pool, user_input="发版负责人是谁")
    assert "遗忘" in ctxFallback[0]["content"] or "软删除" in ctxFallback[0]["content"]


def test_orchestratorPoolAndNonPoolMarkRetractionPreserveCitationsAndRecordTrace(monkeypatch):
    """ContextOrchestrator 池路径/非池路径均附反撤回标记、不破坏 citation 句柄且写 health trace。"""
    from neurova.cognitive_layers.memory_layer.freshness import RETRACTION_MARK_ENV

    monkeypatch.setenv(RETRACTION_MARK_ENV, "1")
    memories = [
        {
            "id": "m-good",
            "content": "当前构建机器为 node-2",
            "lifecycle_stage": "active",
            "metadata": {},
        },
        {
            "id": "m-retracted",
            "content": "历史构建机器为 node-1",
            "lifecycle_stage": "active",
            "metadata": {
                "memoryDiscipline": {"status": "superseded", "supersededBy": "m-good"}
            },
        },
    ]

    # 1. 池路径（带 CitationRegistry，标记不得破坏 <memory_citation ref="..."/> 解析）
    pool = ContextPool(agent_id="agent-hs29", user_id="alice", max_tokens=8000)
    orchPool = _makeOrchestrator(use_pool=True, pool=pool)
    reg = CitationRegistry()
    for m in memories:
        reg.register(m)
    ctxPool = asyncio.run(
        orchPool.build_context(
            user_input="构建机器是哪台",
            relevant_memories=memories,
            citation_registry=reg,
        )
    )
    poolUser = ctxPool[-1]["content"]
    assert "当前构建机器为 node-2" in poolUser
    assert "历史构建机器为 node-1" in poolUser
    assert "取代" in poolUser
    citations = extract_citations(poolUser, registry=reg)
    assert {c["memory_id"] for c in citations} == {"m-good", "m-retracted"}
    poolTrace = orchPool.get_context_health()["retraction_markers"]
    assert poolTrace["hits"] == 1
    assert poolTrace["retracted"] == 1

    # 2. 历史池抽回的已失效记忆行同样受单源标记保护
    pool2 = ContextPool(agent_id="agent-hs29", user_id="alice", max_tokens=8000)
    orchDraw = _makeOrchestrator(use_pool=True, pool=pool2)
    pool2.add_context(
        ContextInput(
            source=ContextSource.MEMORY,
            content="归档池中的已撤销口令策略",
            metadata={
                "lifecycle_stage": "forgotten",
                "agent_id": "agent-hs29",
                "neuser_id": "default",
                "user_id": "default",
            },
        ),
        session_id="sess-hs29",
    )
    ctxDrawn = asyncio.run(
        orchDraw.build_context(
            user_input="归档池中的已撤销口令策略",
            relevant_memories=[],
        )
    )
    drawnUser = ctxDrawn[-1]["content"]
    assert "归档池中的已撤销口令策略" in drawnUser
    assert "[状态提示：" in drawnUser
    assert orchDraw.get_context_health()["retraction_markers"]["hits"] >= 1

    # 3. 非池路径
    orchNonPool = _makeOrchestrator(use_pool=False)
    ctxNonPool = asyncio.run(
        orchNonPool.build_context(
            user_input="构建机器是哪台",
            relevant_memories=memories,
        )
    )
    nonPoolUser = ctxNonPool[-1]["content"]
    assert "取代" in nonPoolUser
    assert orchNonPool.get_context_health()["retraction_markers"]["hits"] == 1


def test_chatRetrievalMarksRetractedWithScopeIsolationAndMatchesStandingSingleSource(tmp_path, monkeypatch):
    """真实 MemoryManager：作用域隔离 + ChatRetrievalMixin 读面标 trace + 与 standing_answers 单源一致。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as saMod
    from neurova.cognitive_layers.memory_layer.freshness import (
        RETRACTION_MARK_ENV,
        retractionStatusOf,
    )
    from neurova.agent.memory_retrieval_chain import RetrievalQuality, RetrievalResult

    monkeypatch.setenv(RETRACTION_MARK_ENV, "1")
    manager = MemoryManager(
        db_path=str(tmp_path / "hs29.db"),
        agent_id="agent-hs29",
        enable_buffer=False,
    )

    # Alice 作用域写入两条记忆，一条正常、一条标记为 superseded/stale
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        liveId = manager.remember("Alice 的发布审批人是张三", category="general")
        staleId = manager.remember("Alice 的旧发布审批人是李四", category="general")
        staleMem = manager._memories[staleId]
        staleMem.metadata["memoryDiscipline"] = {
            "status": "superseded",
            "supersededBy": liveId,
            "supersededBasis": "内部机密讨论内容",
        }
        manager._persist_memory(staleMem)

    # Bob 作用域写入一条同主题活跃记忆
    with manager.request_scope(neuser_id="tenant-1", user_id="bob"):
        bobId = manager.remember("Bob 的发布审批人是王五", category="general")

    # 单源守卫：standing_answers._retractionStateForBasedOn 与 retractionStatusOf 判定一致
    aliceRow = manager._memories[staleId]
    bobRow = manager._memories[bobId]
    saAlice = saMod._retractionStateForBasedOn({staleId: aliceRow, liveId: manager._memories[liveId]}, [staleId, liveId])
    saBob = saMod._retractionStateForBasedOn({bobId: bobRow}, [bobId])
    assert retractionStatusOf(aliceRow)["retracted"] is True
    assert saAlice["retracted"] and saAlice["retracted"][0]["id"] == staleId
    assert retractionStatusOf(bobRow)["retracted"] is False
    assert saBob["retracted"] == []

    # ChatRetrievalMixin._retrieve_memories 读面消费：只对 Alice 作用域返回并打标与写 trace
    fakeResult = RetrievalResult(
        memories=[aliceRow.to_dict(), manager._memories[liveId].to_dict()],
        source="memory_manager",
        quality=0.9,
        quality_level=RetrievalQuality.EXCELLENT,
        retrieval_time=0.01,
    )
    fakeChain = SimpleNamespace(retrieve=AsyncMock(return_value=fakeResult))
    retriever = _DummyChatRetriever(manager, fakeChain)
    ctx = SimpleNamespace(
        user_input="发布审批人是谁",
        session_id="sess-alice",
        trace_id="trace-hs29",
        reasoning_trace_id=None,
        relevant_memories=[],
        metadata={
            "user_id": "alice",
            "neuser_id": "tenant-1",
            "tenant_id": "tenant-1",
            "memory_scope": {"neuser_id": "tenant-1", "user_id": "alice"},
            "chat_scope": "direct",
        },
    )

    asyncio.run(
        retriever._retrieve_memories(
            ctx,
            {
                "collab": False,
                "room_id": "",
                "channel_group": False,
                "channel": "",
                "chat_id": "",
            },
        )
    )

    assert len(ctx.relevant_memories) == 2
    byId = {m["id"]: m for m in ctx.relevant_memories}
    assert byId[staleId]["metadata"]["retraction_status"] == "retracted"
    assert "retraction_status" not in byId[liveId]["metadata"]
    trace = ctx.metadata["retraction_trace"]
    assert trace["hits"] == 1
    assert trace["retracted"] == 1
    # Bob 的记忆未被混入
    assert bobId not in byId
