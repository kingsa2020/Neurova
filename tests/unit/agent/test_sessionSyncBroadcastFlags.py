# -*- coding: utf-8 -*-
"""会话同步广播标志时序判据。

修复目标（审计 §2.2.3）：
1. `_sync_event` 只在事件真正写入会话历史后返回成功，异常/未接受返回 False；
2. 流式工具结果标志改为回合级 `ctx` 字段，广播成功才置位，失败不抑制聚合兜底，
   同 agent 并发回合互不串扰；
3. 定稿广播结果写入回合结果 `reply_final_synced`，供渠道路由判断是否补发。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.agent.chat_context import ChatContext
from neurova.agent.chat_pipeline import ChatPipeline
from neurova.sync.session_sync_manager import EventType


class _FakeSync:
    def __init__(self, mode: str = "ok"):
        self.mode = mode
        self.events = []
        self.external = {}

    def register_or_create_session(self, *, session_id, user_id, agent_id="default", external_id=None, metadata=None, **kw):
        sid = session_id or "default"
        if external_id:
            self.external[external_id] = sid
        return SimpleNamespace(session_id=sid, user_id=user_id, history=[])

    async def broadcast_event(self, session_id, event, **kw):
        if self.mode == "raise":
            raise RuntimeError("broadcast down")
        if self.mode == "drop":
            return 0
        event.seq = len(self.events) + 1
        self.events.append(event)
        return 1

    def get_session_by_external_id(self, external_id):
        sid = self.external.get(external_id)
        if not sid:
            return None
        return SimpleNamespace(session_id=sid)


def _fakeAgent():
    return SimpleNamespace(
        config=SimpleNamespace(agent_id="agent-x", user_id="owner", llm_config=SimpleNamespace(model="m")),
        memory_manager=None,
        current_reasoning="",
        _tool_messages_list=[],
        loop=None,
        context_orchestrator=SimpleNamespace(
            build_tools_for_llm=lambda: None,
            mark_last_view_seen=lambda: None,
        ),
        tool_executor=SimpleNamespace(
            tool_coordinator=None,
            execute_text_tool_calls=None,
        ),
    )


def _patchSync(monkeypatch, fake):
    monkeypatch.setattr("neurova.sync.session_sync_manager.get_session_sync_manager", lambda: fake)


@pytest.mark.asyncio
async def test_syncEventReturnsRecordedFlag(monkeypatch):
    fake = _FakeSync("ok")
    _patchSync(monkeypatch, fake)
    pipeline = ChatPipeline(_fakeAgent())
    ctx = ChatContext(user_input="hi", session_id="s1", metadata={"user_id": "u1"})

    assert await pipeline._sync_event(ctx, EventType.AGENT_REPLY, {"content": "x"}) is True
    assert len(fake.events) == 1

    fake.mode = "raise"
    assert await pipeline._sync_event(ctx, EventType.AGENT_REPLY, {"content": "x"}) is False

    fake.mode = "drop"
    assert await pipeline._sync_event(ctx, EventType.AGENT_REPLY, {"content": "x"}) is False


@pytest.mark.asyncio
async def test_streamToolResultFlagIsTurnScopedAndOnlySetOnSuccess(monkeypatch):
    fake = _FakeSync("ok")
    _patchSync(monkeypatch, fake)
    pipeline = ChatPipeline(_fakeAgent())
    meta = {"user_id": "u1", "emit_session_sync": True}
    ctx1 = ChatContext(user_input="a", session_id="s1", metadata=dict(meta))
    ctx2 = ChatContext(user_input="b", session_id="s2", metadata=dict(meta))

    await pipeline._emitStreamSync(ctx1, "tool_result", {"name": "echo", "content": "ok"})
    assert ctx1.sync_tool_events_emitted is True
    assert ctx2.sync_tool_events_emitted is False

    failed = ChatContext(user_input="c", session_id="s3", metadata=dict(meta))
    fake.mode = "raise"
    await pipeline._emitStreamSync(failed, "tool_result", {"name": "echo", "content": "fail"})
    assert failed.sync_tool_events_emitted is False
    assert failed.sync_tool_events_failed is True

    # 一次失败后即使后续成功也不得抑制聚合兜底
    fake.mode = "ok"
    await pipeline._emitStreamSync(failed, "tool_result", {"name": "echo", "content": "later"})
    assert failed.sync_tool_events_emitted is False


@pytest.mark.asyncio
async def test_llmCallFallsBackToAggregatedToolResultWhenStreamFailed(monkeypatch):
    fake = _FakeSync("ok")
    _patchSync(monkeypatch, fake)
    pipeline = ChatPipeline(_fakeAgent())

    async def _noop(*args, **kwargs):
        return None

    async def _callLegacy(ctx):
        return "ok"

    async def _executeTools(reply, user_input):
        return reply

    pipeline._agent.context_orchestrator.build_tools_for_llm = _noop
    pipeline._agent.tool_executor.execute_text_tool_calls = _executeTools
    monkeypatch.setattr(pipeline, "_resolve_task_profile", _noop)
    monkeypatch.setattr(pipeline, "_apply_thinking_effort", lambda ctx: None)
    monkeypatch.setattr(pipeline, "_autoCompactContextIfNeeded", _noop)
    monkeypatch.setattr(pipeline, "_call_legacy", _callLegacy)
    monkeypatch.setattr(pipeline, "_backfillProviderCacheUsage", lambda ctx: False)
    monkeypatch.setattr(pipeline, "_clear_vision_routing", lambda ctx: None)
    monkeypatch.setattr(pipeline, "_recordExplicitToolOutcome", lambda ctx, msgs: None)
    monkeypatch.setattr(pipeline, "_collect_tool_messages", lambda: [{"type": "tool_result", "tool_name": "echo", "result": "ok"}])

    # 流式工具结果已成功且无失败 → 抑制聚合广播
    ctx = ChatContext(
        user_input="hi", session_id="s1", metadata={"user_id": "u1"},
        sync_tool_events_emitted=True, sync_tool_events_failed=False,
    )
    await pipeline._step_llm_call(ctx)
    assert not [e for e in fake.events if e.event_type == EventType.AGENT_TOOL_RESULT]

    # 流式曾失败 → 聚合广播必须兜底
    fake.events.clear()
    ctx2 = ChatContext(
        user_input="hi", session_id="s2", metadata={"user_id": "u1"},
        sync_tool_events_emitted=False, sync_tool_events_failed=True,
    )
    await pipeline._step_llm_call(ctx2)
    assert len([e for e in fake.events if e.event_type == EventType.AGENT_TOOL_RESULT]) == 1


@pytest.mark.asyncio
async def test_executeStepsExposesReplyFinalSyncedResult(monkeypatch):
    fake = _FakeSync("ok")
    _patchSync(monkeypatch, fake)
    pipeline = ChatPipeline(_fakeAgent())

    async def _noop(*args, **kwargs):
        return None

    async def _fakeLlm(ctx):
        ctx.reply = "hello"

    async def _fakePost(ctx):
        ctx.result = {"text": ctx.reply}

    for name in (
        "_init_agent_state", "_step_activity_tracking", "_step_pre_llm_checks",
        "_step_inject_attachments", "_step_persist_user_early",
        "_step_retrieve_and_build_context",
    ):
        monkeypatch.setattr(pipeline, name, _noop)
    monkeypatch.setattr(pipeline, "_flush_vision_attachments", lambda ctx: None)
    monkeypatch.setattr(pipeline, "_step_llm_call", _fakeLlm)
    monkeypatch.setattr(pipeline, "_applyAnswerFactGuard", lambda ctx: None)
    monkeypatch.setattr(pipeline, "_step_post_processing", _fakePost)
    monkeypatch.setattr(pipeline, "_collect_tool_messages", lambda: [])

    okCtx = ChatContext(user_input="hi", session_id="s1", metadata={"user_id": "u1"})
    result = await pipeline._execute_steps(okCtx)
    assert result["reply_final_synced"] is True

    fake.mode = "raise"
    badCtx = ChatContext(user_input="hi", session_id="s2", metadata={"user_id": "u1"})
    result2 = await pipeline._execute_steps(badCtx)
    assert result2["reply_final_synced"] is False

    emptyCtx = ChatContext(user_input="hi", session_id="s3", metadata={"user_id": "u1"})
    async def _emptyLlm(ctx):
        ctx.reply = ""
    monkeypatch.setattr(pipeline, "_step_llm_call", _emptyLlm)
    fake.mode = "ok"
    emptyResult = await pipeline._execute_steps(emptyCtx)
    assert emptyResult["reply_final_synced"] is False