"""A5：分诊缓存键必须绑定对话内容指纹，不能只看 conversation_id。

根因：`triage_message` 先按 md5(conversation_id) 查 300s 缓存再取消息历史，
同一会话 5 分钟内的新消息永远命中旧结论。改为先取历史、以消息内容指纹
参与缓存键；内容一变即重判。
"""

import asyncio
import json

import pytest

from neurova.llm.interfaces.provider_interface import CallResult, ProviderConfig
from neurova.llm.triage import SmallBrainTriageGate, reset_small_brain_triage_gate
from neurova.sync.session_sync_manager import (
    EventType,
    SessionEvent,
    get_session_sync_manager,
    reset_session_sync_manager,
)


@pytest.fixture(autouse=True)
def _isolatedSingletons():
    reset_session_sync_manager()
    reset_small_brain_triage_gate()
    yield
    reset_session_sync_manager()
    reset_small_brain_triage_gate()


def _seedConversation(session_id: str) -> str:
    manager = get_session_sync_manager()
    session = manager.create_session(
        user_id="a5-user", agent_id="a5-agent", external_id=session_id
    )
    session.add_event(
        SessionEvent(
            event_type=EventType.USER_MESSAGE,
            session_id=session.session_id,
            payload={"content": "帮我检查这个文件"},
        )
    )
    return session.session_id


def _callResult(actionable: bool, reason: str) -> CallResult:
    return CallResult(
        content=json.dumps({"actionable": actionable, "reason": reason}),
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        model="gpt-4o-mini",
        finish_reason="stop",
        latency_seconds=0.01,
    )


def testCacheKeyChangesWhenConversationContentChanges(monkeypatch):
    session_id = _seedConversation("a5-conv-1")
    gate = SmallBrainTriageGate(
        provider_config=ProviderConfig(api_key="k", model_name="gpt-4o-mini")
    )
    calls = []

    async def _fakeCall(messages):
        calls.append(messages)
        return _callResult(actionable=len(calls) >= 2, reason=f"call-{len(calls)}")

    monkeypatch.setattr(gate, "_call_triage_model", _fakeCall)

    first = asyncio.run(gate.triage_message(session_id))
    assert first.actionable is False
    assert len(calls) == 1

    # 内容未变：复用缓存，不重复调模型
    cached = asyncio.run(gate.triage_message(session_id))
    assert cached.actionable is False
    assert len(calls) == 1

    # 对话推进：新增消息后旧缓存必须失效、重新分诊
    manager = get_session_sync_manager()
    session = manager.get_session(session_id)
    assert session is not None
    session.add_event(
        SessionEvent(
            event_type=EventType.USER_MESSAGE,
            session_id=session_id,
            payload={"content": "请立刻处理，有新需求"},
        )
    )

    second = asyncio.run(gate.triage_message(session_id))
    assert len(calls) == 2, "新增消息后不得命中旧缓存"
    assert second.actionable is True
    assert second.conversation_hash != first.conversation_hash


def testConversationHashIncludesHistoryContent():
    gate = SmallBrainTriageGate()
    history_a = [{"role": "user", "content": "甲"}, {"role": "assistant", "content": "乙"}]
    history_b = [{"role": "user", "content": "甲"}, {"role": "assistant", "content": "丙"}]

    hash_a1 = gate._generate_conversation_hash("conv-x", history_a)
    hash_a2 = gate._generate_conversation_hash("conv-x", history_a)
    hash_b = gate._generate_conversation_hash("conv-x", history_b)

    assert hash_a1 == hash_a2
    assert hash_a1 != hash_b
