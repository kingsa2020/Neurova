"""Web 侧实时观察渠道回合：不依赖外部出站流开关，思考/工具先于定稿，且可中途订阅。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio

from neurova.agent.chat_pipeline import ChatContext, ChatPipeline
from neurova.channels.base import ChannelAdapter, ChannelConfig, ChannelEventType, ChannelMessage
from neurova.channels.channel_router import install_channel_router, process_inbound
from neurova.channels.manager import ChannelManager
from neurova.core import agent_run_store
from neurova.knowledge.foundation import knowledge_facts
from neurova.sync.session_sync_manager import EventType, get_session_sync_manager, reset_session_sync_manager


class RecordingAdapter(ChannelAdapter):
    def __init__(self, *, stream_mode: bool, streamOutSupported: bool = True):
        super().__init__(ChannelConfig(
            channel_type="feishu", use_stream=False,
            extra={
                "stream_mode": stream_mode, "stream_flush_chars": 1,
                "stream_flush_interval": 0.01, "show_thinking": False,
                "show_tool_messages": False,
            },
        ))
        self.streamOutSupported = streamOutSupported
        self.sent: list[tuple] = []
        self.arrived = asyncio.Event()

    async def connect(self):
        self._connected = True
        return True

    async def disconnect(self):
        self._connected = False

    async def send_message(self, chat_id, content, message_type="text", **kwargs):
        self.sent.append((chat_id, content, message_type, dict(kwargs)))
        self.arrived.set()
        return f"m-{len(self.sent)}"


class PausedLoop:
    def __init__(self, release: asyncio.Event, first_produced: asyncio.Event | None = None):
        self.release = release
        self.first_produced = first_produced

    async def predict_step(self, *, stream, **kwargs):
        assert stream

        async def generate():
            yield {"type": "reasoning", "data": "内部思考"}
            yield {"type": "tool_call", "data": {
                "id": "c1",
                "function": {
                    "name": "vault_read",
                    "arguments": json.dumps({"password": "hunter2", "path": "/tmp/a"}),
                },
            }}
            yield {"type": "tool_result", "data": {
                "role": "tool", "tool_call_id": "c1", "name": "vault_read",
                "content": json.dumps({"ok": True, "note": "done"}),
            }}
            yield {"type": "content", "data": "第一段"}
            if self.first_produced is not None:
                self.first_produced.set()
            await asyncio.wait_for(self.release.wait(), timeout=5)
            yield {"type": "content", "data": "第二段"}
            yield {"type": "done", "finish_reason": "stop", "reply": "第一段第二段"}

        return generate()


class LocalAgent:
    def __init__(self, release: asyncio.Event, first_produced: asyncio.Event | None = None):
        self.config = SimpleNamespace(agent_id="default", user_id="owner", llm_config=SimpleNamespace(model="local"))
        self.loop = PausedLoop(release, first_produced)
        self.current_reasoning = ""
        self._tool_messages_list = []
        self.stream_started: list[bool] = []

    def set_current_reasoning(self, value):
        self.current_reasoning = value or ""

    def reset_tool_messages(self):
        self._tool_messages_list = []

    def set_request_identity(self, **kwargs):
        pass

    def get_tool_messages_snapshot(self):
        return list(self._tool_messages_list)

    async def chat(self, user_input, session_id=None, metadata=None, **kwargs):
        ctx = ChatContext(
            user_input=user_input, stream=bool(kwargs.get("stream", False)),
            session_id=session_id, metadata=metadata,
            event_emitter=kwargs.get("event_emitter"),
        )
        pipeline = ChatPipeline(self)
        pipeline._init_agent_state(ctx)
        self.stream_started.append(bool(ctx.stream))
        if ctx.stream:
            ctx.reply = await pipeline._call_loop_stream(ctx, tools_for_llm=None)
        else:
            ctx.reply = "第一段第二段"
        await pipeline._sync_final_reply(ctx)
        return {"text": ctx.reply}


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_CHANNEL_INGRESS_DB", str(tmp_path / "ingress.db"))
    monkeypatch.setenv("NEUROVA_CHANNEL_OUTBOUND_LEDGER_DB", str(tmp_path / "outbound.db"))
    monkeypatch.setenv("NEUROVA_RUN_STORE_DB", str(tmp_path / "turns.db"))
    agent_run_store.reset_agent_run_store()
    reset_session_sync_manager()
    monkeypatch.setattr("neurova.channels.manager._session_sync_manager", None)
    facts = knowledge_facts.KnowledgeFactStore(str(tmp_path / "facts.db"))
    monkeypatch.setattr(knowledge_facts, "get_knowledge_fact_store", lambda: facts)
    monkeypatch.setattr(ChannelManager, "_instance", None)
    manager = ChannelManager.get_instance()
    manager.ingress_queue = False
    yield manager
    await manager.stop()
    facts.close()
    reset_session_sync_manager()
    agent_run_store.reset_agent_run_store()


def _message(chat_id="chat-a", sender="sender-1", agent_id="default"):
    return ChannelMessage(
        channel_type="feishu", message_id="round-1", sender_id=sender,
        sender_name=sender, content="触发", chat_id=chat_id, chat_type="p2p",
        metadata={"agent_id": agent_id},
    )


def _attachWeb(session_id: str):
    received = []

    async def onEvent(event):
        received.append(event)

    sync = get_session_sync_manager()
    sync.register_channel(session_id=session_id, channel_type="web-chat-test", send_callback=onEvent)
    return received


@pytest.mark.asyncio
@pytest.mark.parametrize("stream_mode", [False, True])
async def testWebSeesThinkingToolsAndContentForBothOutboundModes(env, stream_mode):
    manager = env
    adapter = RecordingAdapter(stream_mode=stream_mode)
    manager.register_adapter(adapter)
    release = asyncio.Event()
    agent = LocalAgent(release)
    install_channel_router(manager, lambda _: agent)
    message = _message()
    scope = manager.resolve_session_scope_id(message)

    sync = get_session_sync_manager()
    sync.register_or_create_session(session_id=scope, user_id="owner", agent_id="default", external_id=scope)
    web = _attachWeb(scope)
    firstChunk = asyncio.Event()

    async def watch():
        while True:
            if any(e.event_type == EventType.AGENT_STREAM_CHUNK for e in web):
                firstChunk.set()
                return
            await asyncio.sleep(0.005)

    watcher = asyncio.create_task(watch())
    task = asyncio.create_task(adapter._emit_event(ChannelEventType.MESSAGE_RECEIVED, message))
    try:
        await asyncio.wait_for(firstChunk.wait(), timeout=2.0)
    finally:
        watcher.cancel()
    # 模型尚未结束：Web 已应看到思考、工具与首段；外部只收到正文（流开）或尚未收到（流关）
    live_types = [e.event_type for e in web]
    assert EventType.AGENT_THINKING in live_types
    assert EventType.AGENT_TOOL_CALL in live_types
    assert EventType.AGENT_TOOL_RESULT in live_types
    if stream_mode:
        assert adapter.arrived.is_set()
        assert "".join(content for _, content, _, _ in adapter.sent) == "第一段"
    else:
        assert adapter.sent == []

    release.set()
    await asyncio.wait_for(task, timeout=5)
    assert agent.stream_started == [True]

    serialized = json.dumps([e.to_dict() for e in web], ensure_ascii=False)
    assert "hunter2" not in serialized, "工具参数中的密码未脱敏就进入 Web 事件"
    callEvents = [e for e in web if e.event_type == EventType.AGENT_TOOL_CALL]
    resultEvents = [e for e in web if e.event_type == EventType.AGENT_TOOL_RESULT]
    chunkEvents = [e for e in web if e.event_type == EventType.AGENT_STREAM_CHUNK]
    replyEvents = [e for e in web if e.event_type == EventType.AGENT_REPLY]
    thinkingEvents = [e for e in web if e.event_type == EventType.AGENT_THINKING and e.payload.get("content")]

    assert callEvents and callEvents[0].payload["name"] == "vault_read"
    assert resultEvents and resultEvents[0].payload["name"] == "vault_read"
    assert "done" in resultEvents[0].payload["result"]
    assert "".join(str(e.payload.get("content", "")) for e in chunkEvents) == "第一段第二段"
    assert [e.payload.get("content") for e in replyEvents] == ["第一段第二段"], "定稿只能广播一次"
    assert thinkingEvents and thinkingEvents[0].payload["content"] == "内部思考"

    order = {kind: next(i for i, e in enumerate(web) if e.event_type == kind)
             for kind in (EventType.AGENT_THINKING, EventType.AGENT_TOOL_CALL,
                          EventType.AGENT_TOOL_RESULT, EventType.AGENT_STREAM_CHUNK, EventType.AGENT_REPLY)}
    assert order[EventType.AGENT_THINKING] < order[EventType.AGENT_TOOL_CALL] < order[EventType.AGENT_TOOL_RESULT] < order[EventType.AGENT_REPLY]
    assert order[EventType.AGENT_STREAM_CHUNK] < order[EventType.AGENT_REPLY]

    userVisibleExternal = "".join(content for _, content, _, _ in adapter.sent)
    assert userVisibleExternal == "第一段第二段"
    assert "内部思考" not in userVisibleExternal and "vault_read" not in userVisibleExternal
    if stream_mode:
        assert all(row[3].get("stream_id") for row in adapter.sent)
    else:
        assert len(adapter.sent) == 1 and "stream_id" not in adapter.sent[0][3]


@pytest.mark.asyncio
async def testMidSubscribeReplaysThinkingToolsAndChunkBeforeDone(env):
    manager = env
    adapter = RecordingAdapter(stream_mode=False, streamOutSupported=False)
    manager.register_adapter(adapter)
    release = asyncio.Event()
    firstProduced = asyncio.Event()
    install_channel_router(manager, lambda _: LocalAgent(release, firstProduced))
    message = _message(chat_id="chat-mid")
    scope = manager.resolve_session_scope_id(message)
    sync = get_session_sync_manager()
    sync.register_or_create_session(session_id=scope, user_id="owner", agent_id="default", external_id=scope)

    task = asyncio.create_task(adapter._emit_event(ChannelEventType.MESSAGE_RECEIVED, message))
    try:
        await asyncio.wait_for(firstProduced.wait(), timeout=2.0)
        for _ in range(100):
            session = sync.get_session(scope)
            if any(e.event_type == EventType.AGENT_STREAM_CHUNK for e in session.get_history(limit=50)):
                break
            await asyncio.sleep(0.01)
        replayed = sync.get_session(scope).get_history(limit=50)
        replayTypes = [e.event_type for e in replayed]
        assert EventType.AGENT_THINKING in replayTypes
        assert EventType.AGENT_TOOL_CALL in replayTypes
        assert EventType.AGENT_TOOL_RESULT in replayTypes
        assert EventType.AGENT_STREAM_CHUNK in replayTypes
        assert EventType.AGENT_REPLY not in replayTypes, "回合尚未结束，重放里不应有定稿"
        assert max(replayTypes.index(EventType.AGENT_THINKING),
                   replayTypes.index(EventType.AGENT_TOOL_CALL),
                   replayTypes.index(EventType.AGENT_TOOL_RESULT)) < len(replayTypes)

        web = _attachWeb(scope)
        release.set()
        await asyncio.wait_for(task, timeout=5)
        liveTypes = [e.event_type for e in web]
        assert EventType.AGENT_STREAM_CHUNK in liveTypes
        assert EventType.AGENT_REPLY in liveTypes
        assert "".join(str(e.payload.get("content", "")) for e in web
                       if e.event_type == EventType.AGENT_STREAM_CHUNK) == "第二段"
        assert [e.payload.get("content") for e in web if e.event_type == EventType.AGENT_REPLY] == ["第一段第二段"]
    finally:
        if not task.done():
            release.set()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def testSessionSwitchIsolationKeepsOtherSessionsOutOfWeb(env):
    manager = env
    adapter = RecordingAdapter(stream_mode=False)
    manager.register_adapter(adapter)
    release = asyncio.Event()
    release.set()
    install_channel_router(manager, lambda _: LocalAgent(release))
    msgA = _message(chat_id="chat-a")
    msgB = _message(chat_id="chat-b")
    scopeA = manager.resolve_session_scope_id(msgA)
    scopeB = manager.resolve_session_scope_id(msgB)
    assert scopeA != scopeB
    sync = get_session_sync_manager()
    sync.register_or_create_session(session_id=scopeA, user_id="owner", agent_id="default", external_id=scopeA)
    sync.register_or_create_session(session_id=scopeB, user_id="owner", agent_id="default", external_id=scopeB)
    webA = _attachWeb(scopeA)

    await adapter._emit_event(ChannelEventType.MESSAGE_RECEIVED, msgA)
    countAfterA = len(webA)
    assert countAfterA > 0
    await adapter._emit_event(ChannelEventType.MESSAGE_RECEIVED, msgB)
    assert len(webA) == countAfterA, "用户切到其他会话后，A 会话订阅不应收到 B 会话事件"
    assert all(e.session_id == scopeA for e in webA)
    sessionA = sync.get_session(scopeA)
    sessionB = sync.get_session(scopeB)
    assert [e.payload.get("content") for e in sessionB.history if e.event_type == EventType.AGENT_REPLY] == ["第一段第二段"]
    assert sessionA.session_id != sessionB.session_id


@pytest.mark.asyncio
async def testSessionSyncPathEmitsRealtimeObservationEvents(env):
    """Session Sync 路径（process_inbound 带 session_id）也须打开实时观察广播。"""
    manager = env
    adapter = RecordingAdapter(stream_mode=False, streamOutSupported=False)
    manager.register_adapter(adapter)
    release = asyncio.Event()
    agent = LocalAgent(release)
    session_id = "sync-live-1"
    sync = get_session_sync_manager()
    sync.register_or_create_session(
        session_id=session_id, user_id="sync-user", agent_id="default", external_id=session_id,
    )
    web = _attachWeb(session_id)

    task = asyncio.create_task(process_inbound(
        manager, _message(chat_id="sync-chat"), lambda _: agent,
        session_id=session_id,
        turn_identity={"user_id": "sync-user", "neuser_id": "sync-user", "bound": "true"},
    ))
    try:
        for _ in range(300):
            if any(e.event_type == EventType.AGENT_STREAM_CHUNK for e in web):
                break
            await asyncio.sleep(0.01)
        live_types = [e.event_type for e in web]
        assert EventType.AGENT_THINKING in live_types
        assert EventType.AGENT_TOOL_CALL in live_types
        assert EventType.AGENT_TOOL_RESULT in live_types
        assert EventType.AGENT_STREAM_CHUNK in live_types
        assert EventType.AGENT_REPLY not in live_types
        assert adapter.sent == []
    finally:
        release.set()

    reply = await asyncio.wait_for(task, timeout=5)
    assert agent.stream_started == [True]
    assert adapter.sent == []
    assert reply == ["第一段第二段"]
    chunkEvents = [e for e in web if e.event_type == EventType.AGENT_STREAM_CHUNK]
    replyEvents = [e for e in web if e.event_type == EventType.AGENT_REPLY]
    assert "".join(str(e.payload.get("content", "")) for e in chunkEvents) == "第一段第二段"
    assert [e.payload.get("content") for e in replyEvents] == ["第一段第二段"]
