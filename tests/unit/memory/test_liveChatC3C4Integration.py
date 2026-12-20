# -*- coding: utf-8 -*-
"""HS-30 C3/C4 活聊天端到端集成测试（常驻答案短路 / 自然问句匹配 / 引用失效 / 端点记忆 / 跨作用域负例）。

纪律：
- 不用 MagicMock 冒充业务对象：全链路使用真实 MemoryManager、真实 MemoryRetrievalChain、
  真实 ContextOrchestrator / ContextBuilder / UnifiedContextInjector 与真 FastAPI 路由；
- 确定性种子与冻结时钟（不接付费模型，CI 可常驻）；
- 覆盖 5 条端到端契约：
  1. 常驻答案命中 → 短路零检索（真实 chain 的 total_retrievals 保持 0，探针 retriever 零调用）；
  2. 自然问句主题匹配命中（refreshStandingAnswers 写入主题 → lookupStandingAnswer 命中）；
  3. 引用失效 → 上下文含反撤回标记且编排器 health trace 计数 >= 1；
  4. `/api/context/build` 与 `/build/v2` 返回带记忆的来源（`sources` 含 `"memories"`）；
  5. 跨作用域/跨用户负例不可见（Bob 请求与上下文构建均不得混入 Alice 记忆）。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.agent.chat_pipeline import ChatContext
from neurova.agent.chat_retrieval import ChatRetrievalMixin
from neurova.agent.memory_retrieval_chain import (
    MemoryRetrievalChain,
    RetrievalContext,
    RetrievalQuality,
    RetrievalResult,
)
from neurova.cognitive_layers.memory_layer import standing_answers as sa
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.collaboration.memory_scope import turnScopeContext
from neurova.context.builder import ContextBuilder
from neurova.context.injector import UnifiedContextInjector
from neurova.context.orchestrator import ContextOrchestrator

pytestmark = pytest.mark.timeout(300)

FROZEN_NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)


class _RecordingRetriever:
    """真实 Retriever 协议探针：记录是否被真 MemoryRetrievalChain 调用（不冒充业务返回值）。"""

    def __init__(self) -> None:
        self.called = 0

    @property
    def name(self) -> str:
        return "recording_probe"

    @property
    def priority(self) -> int:
        return 1

    async def retrieve(self, context: RetrievalContext) -> RetrievalResult:
        self.called += 1
        return RetrievalResult(
            memories=[],
            source="recording_probe",
            quality=0.0,
            quality_level=RetrievalQuality.FAILED,
            retrieval_time=0.0,
        )

    def get_quality_score(self, results, query: str) -> float:
        return 0.0


class _LiveChatRetriever(ChatRetrievalMixin):
    """挂载真实 manager / 真实 MemoryRetrievalChain / 真实 ContextOrchestrator 的活聊天检索器。"""

    def __init__(self, manager: MemoryManager, agent_id: str = "agent-hs30") -> None:
        self.chain = MemoryRetrievalChain()
        self.probe = _RecordingRetriever()
        self.chain.add_retriever(self.probe)
        injector = UnifiedContextInjector(memory_manager=manager, enable_cache=False)
        builder = ContextBuilder(unified_injector=injector)
        agent = SimpleNamespace(
            agent_id=agent_id,
            config=SimpleNamespace(
                agent_id=agent_id,
                soul="你是测试助手",
                behavior_rules=[],
                max_context_tokens=16000,
                llm_model="test-model",
                owner_user_id="alice",
            ),
            soul="你是测试助手",
            memory_manager=manager,
            context_builder=builder,
            unified_injector=injector,
            growth_log_manager=None,
            current_session_id="sess-hs30",
            conversation_history=[],
        )
        self._agent = agent
        self.memory_retrieval_chain = self.chain
        self.trace_manager = None
        self.context_orchestrator = ContextOrchestrator(agent_ref=agent, use_pool=True)

    def _recordKnowledgeLineage(self, ctx, result):
        return None

    def _recordKnowledgeCostInputs(self, ctx):
        return None


def _makeManager(tmp_path, agent_id: str = "agent-hs30") -> MemoryManager:
    return MemoryManager(
        db_path=str(tmp_path / "hs30.db"),
        agent_id=agent_id,
        enable_buffer=False,
    )


def test_liveChatStandingAnswerShortCircuitsRealChainAndMarksContext(tmp_path):
    """常驻答案命中 → 真 MemoryRetrievalChain 短路零检索，并贯通编排器上下文构建。"""
    manager = _makeManager(tmp_path)
    sa.setStandingGate(True)
    try:
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            src = manager.remember("报销审批需要直属上级与财务双签", memory_type="episodic")
            assert sa.upsertStandingAnswer(
                manager, "报销审批流程", "直属上级与财务双签", [src], now=FROZEN_NOW,
            )
        retriever = _LiveChatRetriever(manager)
        ctx = ChatContext(
            user_input="报销审批流程是什么",
            metadata={
                "user_id": "alice",
                "neuser_id": "alice",
                "tenant_id": "alice",
                "memory_scope": {"neuser_id": "alice", "user_id": "alice"},
                "chat_scope": "direct",
            },
        )
        scopeCtx = turnScopeContext(ctx.metadata, ctx.session_id)
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            asyncio.run(retriever._retrieve_memories(ctx, scopeCtx))

        assert retriever.chain._statistics["total_retrievals"] == 0, "常驻答案命中仍触发真实检索链"
        assert retriever.probe.called == 0
        assert ctx.metadata.get("retrieval_source") == "standing_answer"
        assert ctx.relevant_memories and ctx.relevant_memories[0]["metadata"].get("standing_answer") is True
        assert "双签" in ctx.relevant_memories[0]["content"]

        # 贯通真实 ContextOrchestrator 装配上下文
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            built = asyncio.run(
                retriever.context_orchestrator.build_context(
                    user_input="报销审批流程是什么",
                    relevant_memories=ctx.relevant_memories,
                    session_context=[],
                )
            )
        assert "双签" in built[-1]["content"]
        assert retriever.context_orchestrator.get_context_health()["retraction_markers"]["checked"] == 1
    finally:
        sa.setStandingGate(False)


def test_naturalQuestionMatchesRefreshedStandingTopic(tmp_path):
    """自然问句匹配 refreshStandingAnswers 写出的确定性主题并命中真实常驻答案（含作用域隔离）。"""
    manager = _makeManager(tmp_path)
    sa.setStandingGate(True)
    try:
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            manager.remember("用户偏好使用暗色主题写代码", memory_type="episodic")
            topics = sa.refreshStandingAnswers(manager, now=FROZEN_NOW)
        assert topics, "refreshStandingAnswers 应产出常驻答案主题"
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            hit = sa.lookupStandingAnswer(manager, "我的暗色主题偏好是什么")
        assert hit is not None, "自然问句未命中刷新出的主题"
        assert "暗色主题" in hit["question"]
        assert "暗色主题" in hit["answer"]
        # 跨用户作用域不得命中 Alice 的常驻答案
        with manager.request_scope(neuser_id="bob", user_id="bob"):
            assert sa.lookupStandingAnswer(manager, "我的暗色主题偏好是什么") is None
    finally:
        sa.setStandingGate(False)


def test_retractedSourceShowsRetractionMarkerInLiveChatContextBuild(tmp_path):
    """引用源软删失效 → 活聊天检索与真实编排器上下文均含反撤回标记且 trace 计数 >= 1。"""
    manager = _makeManager(tmp_path)
    sa.setStandingGate(True)
    try:
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            src = manager.remember("报销流程旧口径：纸质单审批", memory_type="episodic")
            sa.upsertStandingAnswer(manager, "报销流程", "纸质单审批", [src], now=FROZEN_NOW)
            manager.forget(src)

        retriever = _LiveChatRetriever(manager)
        ctx = ChatContext(
            user_input="报销流程是什么",
            metadata={
                "user_id": "alice",
                "neuser_id": "alice",
                "tenant_id": "alice",
                "memory_scope": {"neuser_id": "alice", "user_id": "alice"},
                "chat_scope": "direct",
            },
        )
        scopeCtx = turnScopeContext(ctx.metadata, ctx.session_id)
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            asyncio.run(retriever._retrieve_memories(ctx, scopeCtx))
            assert ctx.relevant_memories, "失效引用仍应保留原答案并显式标记"
            assert "引用已失效" in ctx.relevant_memories[0]["content"]
            built = asyncio.run(
                retriever.context_orchestrator.build_context(
                    user_input="报销流程是什么",
                    relevant_memories=ctx.relevant_memories,
                    session_context=[],
                )
            )
        blob = built[-1]["content"]
        assert "引用已失效" in blob or "[状态提示：" in blob
        assert retriever.context_orchestrator.get_context_health()["retraction_markers"]["hits"] >= 1
    finally:
        sa.setStandingGate(False)


@pytest.mark.parametrize("path", ["/v1/context/build", "/v1/context/build/v2"])
def test_httpContextBuildEndpointReturnsMemoriesSource(path, tmp_path, monkeypatch):
    """HS-28 真实 /api/context/build 端点返回带同作用域记忆的来源（sources 含 memories）。"""
    from neurova.api import agent_access
    from neurova.api.endpoints import context as ctx_mod

    manager = _makeManager(tmp_path, agent_id="agent-hs30")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        manager.remember("发布窗口约定：每周五上午发布版本", memory_type="episodic")
    injector = UnifiedContextInjector(memory_manager=manager, enable_cache=False)
    agent = SimpleNamespace(
        context_builder=SimpleNamespace(_unified_injector=injector),
        memory_manager=manager,
        soul="",
    )
    monkeypatch.setattr(agent_access, "agentOwnerById", lambda aid: "alice")
    monkeypatch.setattr(ctx_mod, "_get_context_builder", lambda **kw: None)
    monkeypatch.setattr(ctx_mod, "_get_agent", lambda agent_id="": agent)
    app = FastAPI()
    app.include_router(ctx_mod.router, prefix="/v1/context")
    app.dependency_overrides[ctx_mod.get_current_user] = lambda: {
        "user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice",
    }
    client = TestClient(app)
    resp = client.post(path, json={"agent_id": "agent-hs30", "user_input": "发布窗口约定是什么"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "memories" in (body.get("sources") or []), f"sources 未含 memories: {body.get('sources')}"
    assert "每周五上午发布版本" in body.get("content", "")
    assert body.get("degraded_reason") in (None, "")


@pytest.mark.parametrize("path", ["/v1/context/build", "/v1/context/build/v2"])
def test_httpContextBuildPoolBranchAlsoReturnsMemoriesSource(path, tmp_path, monkeypatch):
    """HS-30 真 ContextPool 正常分支（非降级）同样按作用域注入记忆并返回 memories 来源。"""
    from neurova.api import agent_access
    from neurova.api.endpoints import context as ctx_mod
    from neurova.context_pool import ContextPool

    manager = _makeManager(tmp_path, agent_id="agent-hs30")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        manager.remember("发布窗口约定：每周五上午发布版本", memory_type="episodic")
    injector = UnifiedContextInjector(memory_manager=manager, enable_cache=False)
    agent = SimpleNamespace(
        context_builder=SimpleNamespace(_unified_injector=injector),
        memory_manager=manager,
        soul="",
    )
    pool = ContextPool(user_id="alice", agent_id="agent-hs30", max_tokens=8000)
    monkeypatch.setattr(agent_access, "agentOwnerById", lambda aid: "alice")
    monkeypatch.setattr(ctx_mod, "_get_context_builder", lambda **kw: pool)
    monkeypatch.setattr(ctx_mod, "_get_agent", lambda agent_id="": agent)
    app = FastAPI()
    app.include_router(ctx_mod.router, prefix="/v1/context")
    app.dependency_overrides[ctx_mod.get_current_user] = lambda: {
        "user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice",
    }
    client = TestClient(app)
    resp = client.post(path, json={"agent_id": "agent-hs30", "user_input": "发布窗口约定是什么"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "memories" in (body.get("sources") or []), f"ContextPool 分支 sources 未含 memories: {body.get('sources')}"
    assert "每周五上午发布版本" in body.get("content", "")
    assert body.get("degraded_reason") in (None, "")


def test_crossScopeAndCrossUserNegativeInvisibleInLiveChatAndContext(tmp_path):
    """跨用户/跨作用域负例：Bob 活聊天检索与编排器上下文构建均不可见 Alice 记忆。"""
    manager = _makeManager(tmp_path)
    sa.setStandingGate(True)
    try:
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            src = manager.remember("Alice 专享发布窗口约定：周五上午", memory_type="episodic")
            sa.upsertStandingAnswer(manager, "Alice 发布窗口约定", "周五上午", [src], now=FROZEN_NOW)

        retriever = _LiveChatRetriever(manager)
        bobCtx = ChatContext(
            user_input="Alice 发布窗口约定是什么",
            metadata={
                "user_id": "bob",
                "neuser_id": "bob",
                "tenant_id": "bob",
                "memory_scope": {"neuser_id": "bob", "user_id": "bob"},
                "chat_scope": "direct",
            },
        )
        scopeCtx = turnScopeContext(bobCtx.metadata, bobCtx.session_id)
        with manager.request_scope(neuser_id="bob", user_id="bob"):
            asyncio.run(retriever._retrieve_memories(bobCtx, scopeCtx))
            built = asyncio.run(
                retriever.context_orchestrator.build_context(
                    user_input="Alice 发布窗口约定是什么",
                    relevant_memories=bobCtx.relevant_memories,
                    session_context=[],
                )
            )
        blob = "\n".join(str(m.get("content", "")) for m in built)
        assert "Alice 专享发布窗口约定" not in blob, "跨用户泄露了 Alice 记忆"
        assert all(
            "Alice 专享发布窗口约定" not in str(row.get("content", ""))
            for row in (bobCtx.relevant_memories or [])
        )
    finally:
        sa.setStandingGate(False)
