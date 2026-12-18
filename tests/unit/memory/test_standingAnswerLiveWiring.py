# -*- coding: utf-8 -*-
"""C3/C4 消费面闭环：常驻答案接进主聊天检索链 + 刷新主题可命中。

断点（2026-12-19 复评 §0.3 #1）：
- `UnifiedContextInjector.retrieve_memories` 承载常驻答案短路与反撤回标记，但全仓
  零生产调用；主聊天 `ChatRetrievalMixin._retrieve_memories`（→ MemoryRetrievalChain
  → ContextOrchestrator）无 standing_answers 查找；
- `lookupStandingAnswer` 按整句 `questionSignature` 精确哈希，而 refresh 写入的
  question 是 `_topicOf` 从记忆正文截出的主题短语——生产里自然问句几乎永不命中；
- `ContextBuilder._auto_retrieve_memories` 调 `memory_manager.retrieve_memories`，
  而 MemoryManager 无该方法（AttributeError 被吞 → []），且就算有也不走 injector
  的常驻答案短路。

红灯口径：以下用例在修复前必须红（链路仍走 chain / lookup 返回 None / builder 返回空）。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from neurova.agent.chat_pipeline import ChatContext, ChatPipeline
from neurova.collaboration.memory_scope import turnScopeContext
from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)

NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)


def _mgr(tmp_path, agent_id="c3-chat"):
    return MemoryManager(db_path=str(tmp_path / "chat.db"), agent_id=agent_id, enable_buffer=False)


def _pipeline(manager):
    pipeline = ChatPipeline.__new__(ChatPipeline)
    pipeline._agent = SimpleNamespace(
        memory_manager=manager,
        config=SimpleNamespace(agent_id="c3-chat", user_id="u1"),
        trace_manager=None,
    )
    chain_result = SimpleNamespace(
        memories=[{"id": "chain-hit", "content": "chain 检索结果", "metadata": {}}],
        source="chain",
        quality=0.9,
        quality_level=SimpleNamespace(value="good"),
        metadata={},
        retrieval_time=0.0,
    )
    pipeline._memory_retrieval_chain = MagicMock()
    pipeline._memory_retrieval_chain.retrieve = AsyncMock(return_value=chain_result)
    pipeline._retrievalMetadata = lambda ctx, **kw: {}
    pipeline._recordKnowledgeLineage = lambda *a, **k: None
    pipeline._recordKnowledgeCostInputs = lambda *a, **k: None
    return pipeline


def test_liveChatRetrievalShortCircuitsOnStandingAnswer(tmp_path):
    """主聊天检索链命中常驻答案时短路：零 chain 调用 + metadata 标 standing_answer。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    manager = _mgr(tmp_path)
    src = manager.remember("报销审批需要直属上级与财务双签", memory_type="episodic")
    sa.setStandingGate(True)
    try:
        assert sa.upsertStandingAnswer(
            manager, "报销审批流程", "直属上级与财务双签", [src], now=NOW,
        )
        pipeline = _pipeline(manager)
        ctx = ChatContext(user_input="报销审批流程是什么", metadata={})
        asyncio.run(pipeline._retrieve_memories(
            ctx, turnScopeContext(ctx.metadata, ctx.session_id),
        ))
        assert pipeline._memory_retrieval_chain.retrieve.await_count == 0, (
            "命中常驻答案仍触发 MemoryRetrievalChain 检索"
        )
        assert ctx.relevant_memories, "常驻答案命中后注入列表不得为空"
        row = ctx.relevant_memories[0]
        assert row["metadata"].get("standing_answer") is True
        assert "双签" in row["content"]
    finally:
        sa.setStandingGate(False)


def test_liveChatRetrievalCarriesRetractionMarker(tmp_path):
    """C4 反撤回：主聊天命中常驻答案且 basedOn 失效时，注入文本带显式标记。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    manager = _mgr(tmp_path)
    src = manager.remember("报销流程旧口径：纸质单", memory_type="episodic")
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(manager, "报销流程", "纸质单", [src], now=NOW)
        manager.forget(src)
        pipeline = _pipeline(manager)
        ctx = ChatContext(user_input="报销流程是什么", metadata={})
        asyncio.run(pipeline._retrieve_memories(
            ctx, turnScopeContext(ctx.metadata, ctx.session_id),
        ))
        assert ctx.relevant_memories, "失效引用不改变命中，原答案仍注入"
        text = ctx.relevant_memories[0]["content"]
        assert "引用已失效" in text, f"失效引用未显式标记：{text}"
    finally:
        sa.setStandingGate(False)


def test_lookupMatchesRefreshedTopicFromNaturalQuery(tmp_path):
    """refresh 写出的主题短语可被自然问句确定性命中（不靠整句哈希）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    manager = _mgr(tmp_path)
    manager.remember("用户偏好使用暗色主题", memory_type="episodic")
    sa.setStandingGate(True)
    try:
        topics = sa.refreshStandingAnswers(manager, now=NOW)
        assert topics, "refresh 应写出常驻答案"
        hit = sa.lookupStandingAnswer(manager, "我的暗色主题偏好是什么")
        assert hit is not None, "自然问句未命中 refresh 写入的主题"
        assert "暗色主题" in hit["question"]
        assert "暗色主题" in hit["answer"]
    finally:
        sa.setStandingGate(False)


def test_lookupRejectsUnrelatedQuery(tmp_path):
    """无关问句不得误命中（确定性匹配的负例闸）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    manager = _mgr(tmp_path)
    src = manager.remember("用户偏好使用暗色主题", memory_type="episodic")
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(manager, "用户偏好使用暗色主题", "暗色主题", [src], now=NOW)
        assert sa.lookupStandingAnswer(manager, "明天北京天气怎么样") is None
    finally:
        sa.setStandingGate(False)


def test_lookupAmbiguousTopicsFailSafe(tmp_path):
    """同分命中（多个偏好主题）按歧义 fail-safe 返回 None，不猜一个注入。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    manager = _mgr(tmp_path)
    a = manager.remember("用户偏好使用暗色主题", memory_type="episodic")
    b = manager.remember("用户偏好使用浅色主题", memory_type="episodic")
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(manager, "用户偏好使用暗色主题", "暗色主题", [a], now=NOW)
        sa.upsertStandingAnswer(manager, "用户偏好使用浅色主题", "浅色主题", [b], now=NOW)
        assert sa.lookupStandingAnswer(manager, "我的偏好是什么") is None
    finally:
        sa.setStandingGate(False)


def test_contextBuilderAutoRetrieveUsesInjectorStandingShortCircuit(tmp_path):
    """ContextBuilder 自动检索改走 injector（含常驻短路），不再调不存在的方法被吞成 []。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.context.builder import ContextBuilder
    from neurova.context.injector import UnifiedContextInjector

    manager = _mgr(tmp_path)
    src = manager.remember("报销审批需要直属上级与财务双签", memory_type="episodic")
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(manager, "报销审批流程", "直属上级与财务双签", [src], now=NOW)
        injector = UnifiedContextInjector.__new__(UnifiedContextInjector)
        injector._memory_manager = manager
        injector._logger = __import__("logging").getLogger("c3-builder-test")
        builder = ContextBuilder(unified_injector=injector)
        rows = builder._auto_retrieve_memories("报销审批流程是什么")
        assert rows, "自动检索应返回记忆（旧实现调 MemoryManager.retrieve_memories 恒空）"
        assert rows[0].get("metadata", {}).get("standing_answer") is True
    finally:
        sa.setStandingGate(False)
