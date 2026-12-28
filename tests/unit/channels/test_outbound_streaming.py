# -*- coding: utf-8 -*-
"""从路由、真实适配器到传输边界验证出站流式回复。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from neurova.channels.base import ChannelConfig, ChannelAdapter, ChannelMessage
from neurova.channels.channel_router import install_channel_router, make_handler, process_inbound
from neurova.channels.manager import ChannelManager
from neurova.channels.outbound_stream import OutboundStreamSink


class _FakeAdapter(ChannelAdapter):
    streamOutSupported = True

    def __init__(self, **settings):
        super().__init__(ChannelConfig(channel_type="feishu", extra={
            "stream_mode": True, "stream_flush_chars": 1, **settings,
        }))
        self.sent = []
        self.arrived = asyncio.Event()

    async def connect(self):
        self._connected = True
        return True

    async def disconnect(self):
        self._connected = False

    async def send_message(self, chat_id, content, message_type="text", **kwargs):
        self.sent.append((chat_id, content, message_type, kwargs))
        self.arrived.set()
        return f"m-{len(self.sent)}"


@pytest.fixture
def manager(monkeypatch, tmp_path):
    from neurova.channels.outbound_ledger import OutboundFailureLedger
    from neurova.core import agent_run_store

    monkeypatch.setenv("NEUROVA_RUN_STORE_DB", str(tmp_path / "turns.db"))
    agent_run_store.reset_agent_run_store()
    monkeypatch.setattr(ChannelManager, "_instance", None)
    registry = ChannelManager.get_instance()
    registry.outbound_ledger = OutboundFailureLedger(tmp_path / "outbound.db")
    yield registry
    registry.outbound_ledger.close()
    agent_run_store.reset_agent_run_store()


def inbound(channel="feishu", **metadata):
    return ChannelMessage(
        channel_type=channel, message_id="m1", sender_id="u1", sender_name="u1",
        content="hi", chat_id="c1", chat_type="group", metadata=metadata,
    )


class _StreamingAgent:
    current_reasoning = ""

    def __init__(self):
        self.stream_values = []

    async def chat(self, user_input, session_id=None, metadata=None, **kwargs):
        self.stream_values.append(kwargs.get("stream"))
        emitter = kwargs["event_emitter"]
        emitter("content", "甲")
        emitter("content", "乙")
        return {"text": "甲乙"}


@pytest.mark.asyncio
async def testOutboundStreamSinkSendsBeforeFinish(manager):
    adapter = _FakeAdapter()
    manager.register_adapter(adapter)

    sink = OutboundStreamSink(
        manager,
        channel_type="feishu",
        chat_id="chat-1",
        send_kwargs={"agent_id": "default"},
        flush_chars=1,
        flush_interval=0.5,
    )
    sink.emit("content", "甲")
    await asyncio.wait_for(adapter.arrived.wait(), 1)
    assert len(adapter.sent) == 1
    assert adapter.sent[0][:3] == ("chat-1", "甲", "text")
    sink.emit("content", "乙")
    await sink.finish()
    assert [row[1] for row in adapter.sent] == ["甲", "乙"]
    assert sink.text == "甲乙"


def testRequestedChannelsExposeStreamContract():
    from neurova.channels.dingtalk import DingTalkAdapter
    from neurova.channels.feishu import FeishuAdapter
    from neurova.channels.mqtt import MQTTAdapter
    from neurova.channels.qq_ws import QQWebSocketAdapter
    from neurova.channels.qqbot import QQBotAdapter
    from neurova.channels.telegram_adapter import TelegramAdapter
    from neurova.channels.wecom import WeComAdapter

    classes = (FeishuAdapter, DingTalkAdapter, WeComAdapter, TelegramAdapter,
               QQWebSocketAdapter, QQBotAdapter, MQTTAdapter)
    for cls in classes:
        assert cls.streamOutSupported is True
        assert hasattr(cls, "send_stream_chunk")


def testStreamCapabilityBitsDistinguishIncrementalFromNativeEdit():
    """两个能力位不可混用：streamEdits 才代表原生编辑同一条消息。"""
    from neurova.channels.base import ChannelAdapter
    from neurova.channels.dingtalk import DingTalkAdapter
    from neurova.channels.feishu import FeishuAdapter
    from neurova.channels.mqtt import MQTTAdapter
    from neurova.channels.qq_ws import QQWebSocketAdapter
    from neurova.channels.qqbot import QQBotAdapter
    from neurova.channels.telegram_adapter import TelegramAdapter
    from neurova.channels.wecom import WeComAdapter

    for cls in (FeishuAdapter, TelegramAdapter):
        assert cls.streamEdits is True, f"{cls.__name__} 应在 send_message 内原生编辑"
    for cls in (DingTalkAdapter, WeComAdapter, QQWebSocketAdapter, QQBotAdapter, MQTTAdapter):
        assert cls.streamOutSupported is True
        assert cls.streamEdits is False, f"{cls.__name__} 无原生编辑不得声明 streamEdits"
        assert cls.send_stream_chunk is ChannelAdapter.send_stream_chunk, (
            f"{cls.__name__} 走基类增量消息发送，不得伪装原生编辑"
        )


def testMqttAndTelegramFactoriesKeepStreamConfiguration(monkeypatch):
    from neurova.api.endpoints import channel_config

    from neurova.channels.telegram_adapter import TelegramAdapter
    monkeypatch.setattr(TelegramAdapter, "_verify_token", lambda self: True)
    telegram = channel_config._create_adapter(
        "telegram",
        ChannelConfig(channel_type="telegram", extra={"bot_token": "x", "stream_mode": True}),
    )
    assert telegram.config.extra["stream_mode"] is True

    mqtt = channel_config._create_adapter(
        "mqtt",
        ChannelConfig(channel_type="mqtt", extra={"host": "", "stream_mode": True}),
    )
    assert mqtt.config.extra["stream_mode"] is True


@pytest.mark.asyncio
async def testChannelRouterUsesOutboundStreamAndDoesNotDuplicateText(manager):
    adapter = _FakeAdapter()
    manager.register_adapter(adapter)
    message = inbound()
    agent = _StreamingAgent()
    handler = make_handler(manager, agent_lookup=lambda _agent_id: agent)
    reply = await handler(message)

    assert reply is None
    assert agent.stream_values == [True]
    assert [row[1] for row in adapter.sent] == ["甲", "乙"]


@pytest.mark.asyncio
async def testStreamOwnsDispatchAndDeliversTailOnce(manager):
    adapter = _FakeAdapter()
    manager.register_adapter(adapter, agent_id="second")

    class Agent:
        async def chat(self, *, event_emitter, **kwargs):
            event_emitter("reasoning", "内部")
            event_emitter("content", "先到")
            await asyncio.wait_for(adapter.arrived.wait(), 1)
            event_emitter("tool_result", {"text": "工具"})
            return {"text": "先到，后补"}

    async def lowerPriority(message):
        return "重复回复"

    install_channel_router(manager, lambda _: Agent())
    manager.add_message_handler(lowerPriority, priority=90)
    await manager._dispatch_message(inbound(agent_id="second"))
    assert [row[1] for row in adapter.sent] == ["先到", "，后补"]
    assert [row[3].get("at_user_id") for row in adapter.sent] == ["u1", None]


@pytest.mark.asyncio
async def testFailedChunkRetriesBeforeFollowingContentAndRecoversOnlyTail(manager):
    class Flaky(_FakeAdapter):
        async def send_message(self, chat_id, content, message_type="text", **kwargs):
            mid = await super().send_message(chat_id, content, message_type, **kwargs)
            return None if content == "乙" and len(self.sent) in (2, 3) else mid

    adapter = Flaky()
    manager.register_adapter(adapter)
    install_channel_router(manager, lambda _: _StreamingAgent())
    await manager._dispatch_message(inbound())
    assert [row[1] for row in adapter.sent] == ["甲", "乙", "乙", "乙"]
    assert len(manager.outbound_ledger.queryFailures()) == 1


@pytest.mark.asyncio
async def testResetDiscardsUnsentDraftAndLateEvents(manager):
    adapter = _FakeAdapter(stream_flush_chars=999)
    manager.register_adapter(adapter)

    class Agent:
        async def chat(self, *, event_emitter, metadata, **kwargs):
            self.statusEvents = metadata.get("emit_status_events")
            event_emitter("content", "已作废")
            if self.statusEvents:
                event_emitter("retry", {"reset": True})
            event_emitter("content", "新答案")
            self.emit = event_emitter
            return {"text": "新答案"}

    agent = Agent()
    install_channel_router(manager, lambda _: agent)
    await manager._dispatch_message(inbound())
    agent.emit("content", "过期内容")
    assert agent.statusEvents is True
    assert [row[1] for row in adapter.sent] == ["新答案"]


@pytest.mark.asyncio
async def testCancellationDoesNotFlushPendingDraft(manager):
    adapter = _FakeAdapter(stream_flush_chars=999, stream_flush_interval=0.02)
    manager.register_adapter(adapter)

    class Agent:
        async def chat(self, *, event_emitter, **kwargs):
            event_emitter("content", "取消前的草稿")
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await make_handler(manager, lambda _: Agent())(inbound())
    await asyncio.sleep(0.08)
    assert not adapter.sent
    await asyncio.wait_for(make_handler(manager, lambda _: _StreamingAgent())(inbound()), 3)
    # 第二轮仍沿用 999 字阈值，小回复应合并成一条。
    assert [row[1] for row in adapter.sent] == ["甲乙"]


@pytest.mark.asyncio
async def testSessionSyncDoesNotSendToExternalChat(manager):
    adapter = _FakeAdapter()
    manager.register_adapter(adapter)

    class Agent:
        async def chat(self, **kwargs):
            if kwargs.get("stream"):
                kwargs["event_emitter"]("content", "仅同步")
            return {"text": "仅同步"}

    reply = await process_inbound(
        manager, inbound(), lambda _: Agent(), session_id="sync-session",
        turn_identity={"user_id": "test", "neuser_id": "test", "bound": "true"},
    )
    assert not adapter.sent
    assert reply == ["仅同步"]


@pytest.mark.asyncio
async def testDisabledModeKeepsOriginalAgentCall(manager):
    adapter = _FakeAdapter(stream_mode="false")
    manager.register_adapter(adapter)

    class Agent:
        async def chat(self, user_input, metadata, session_id):
            return {"text": "整条"}

    assert await make_handler(manager, lambda _: Agent())(inbound()) == ["整条"]
    assert not adapter.sent


@pytest.mark.asyncio
async def testContinuousSmallTokensFlushOnElapsedTime(manager):
    adapter = _FakeAdapter()
    manager.register_adapter(adapter)
    sink = OutboundStreamSink(manager, channel_type="feishu", chat_id="chat",
                              flush_chars=9999, flush_interval=0.05)
    try:
        for _ in range(30):
            sink.emit("content", "字")
            await asyncio.sleep(0.005)
        assert adapter.sent
    finally:
        await sink.finish()
    assert "".join(row[1] for row in adapter.sent) == "字" * 30


@pytest.mark.asyncio
async def testTelegramEditsOneMessageAndRollsOver(manager, monkeypatch):
    from neurova.channels.telegram_adapter import TelegramAdapter

    requests = []

    def api(self, method, path, **kwargs):
        name = path.split("/")[-1]
        if name == "getMe":
            return {"ok": True, "result": {"id": 1, "username": "local"}}
        body = kwargs["json"]
        requests.append((name, body.copy()))
        return {"ok": True, "result": {"message_id": body.get("message_id", 100 + len(requests))}}

    monkeypatch.setattr(TelegramAdapter, "_api_request", api)
    monkeypatch.setattr(TelegramAdapter, "_run_poll_forever", lambda self: None)
    adapter = TelegramAdapter()
    adapter.authenticate({"bot_token": "local"})
    manager.register_adapter(adapter)
    sink = OutboundStreamSink(manager, channel_type="telegram", chat_id="123", flush_chars=1)
    sink.emit("content", "开头")
    sink.emit("content", "长" * 4200)
    await sink.finish()
    assert [name for name, _ in requests] == ["sendMessage", "editMessageText", "sendMessage"]
    assert requests[1][1]["message_id"] == 101
    assert requests[1][1]["text"] + requests[2][1]["text"] == "开头" + "长" * 4200
    assert all(len(body["text"]) <= 4096 for _, body in requests)
    await adapter.disconnect()


@pytest.mark.asyncio
async def testFeishuUpdatesOriginalGroupMessage(manager, monkeypatch):
    pytest.importorskip("lark_oapi")
    from lark_oapi.api.im.v1.resource.message import Message
    from neurova.api.endpoints.channel_config import _create_adapter

    calls = []

    def send(self, request):
        text = json.loads(request.request_body.content)["text"]
        calls.append((getattr(request, "message_id", None), text))
        return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id="msg-1"))

    monkeypatch.setattr(Message, "create", send)
    monkeypatch.setattr(Message, "update", send)
    adapter = _create_adapter("feishu", ChannelConfig(
        channel_type="feishu", use_stream=False,
        extra={"stream_mode": True, "stream_flush_chars": 1},
    ))
    manager.register_adapter(adapter)
    install_channel_router(manager, lambda _: _StreamingAgent())
    await manager._dispatch_message(inbound())
    assert calls == [(None, '<at user_id="u1"></at> 甲'), ("msg-1", '<at user_id="u1"></at> 甲乙')]


@pytest.mark.asyncio
async def testDingtalkKeepsWebhookAndOnlyMentionsOnce(manager, monkeypatch):
    from neurova.api.endpoints.channel_config import _create_adapter

    adapter = _create_adapter("dingtalk", ChannelConfig(
        channel_type="dingtalk", use_stream=False,
        extra={"stream_mode": True, "stream_flush_chars": 1},
    ))
    calls = []

    async def deliver(url, content, message_type, at_user_id=""):
        calls.append((url, content, at_user_id))
        return "sent"

    monkeypatch.setattr(adapter, "_send_via_session_webhook", deliver)
    manager.register_adapter(adapter)
    install_channel_router(manager, lambda _: _StreamingAgent())
    await manager._dispatch_message(inbound("dingtalk", session_webhook="local"))
    assert calls == [("local", "甲", "u1"), ("local", "乙", "")]


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [True, False])
async def testEnterpriseWecomSplitsByUtf8Bytes(manager, monkeypatch, streaming):
    from neurova.api.endpoints.channel_config import _create_adapter

    adapter = _create_adapter("wecom", ChannelConfig(
        channel_type="wecom", app_id="app", app_secret="local", use_stream=False,
        extra={"mode": "enterprise", "agentid": "12", "stream_mode": streaming},
    ))
    calls = []

    async def credentials(url):
        return {"errcode": 0, "access_token": "local", "expires_in": 7200}

    async def deliver(url, payload):
        calls.append(payload)
        return {"errcode": 0, "msgid": str(len(calls))}

    monkeypatch.setattr(adapter, "_getJson", credentials)
    monkeypatch.setattr(adapter, "_postJson", deliver)
    manager.register_adapter(adapter)
    content = "文🧩" * 700 + "\n\n尾"

    class Agent:
        async def chat(self, **kwargs):
            if kwargs.get("stream"):
                kwargs["event_emitter"]("content", content)
            return {"text": content}

    install_channel_router(manager, lambda _: Agent())
    await manager._dispatch_message(inbound("wecom"))
    assert "".join(row["text"]["content"] for row in calls) == content
    assert all(row["touser"] == "c1" and row["agentid"] == 12 for row in calls)
    assert all(len(row["text"]["content"].encode()) <= 2048 for row in calls)


@pytest.mark.asyncio
async def testQQRepliesStayOnOriginalGroupMessage(manager, monkeypatch):
    from neurova.channels import qq_ws

    calls = []

    def post(url, json, **kwargs):
        if url == qq_ws.TOKEN_URL:
            return SimpleNamespace(status_code=200, json=lambda: {"access_token": "local"})
        calls.append((url, json.copy()))
        return SimpleNamespace(status_code=200, json=lambda: {"id": "ok"})

    monkeypatch.setattr(qq_ws.requests, "post", post)
    adapter = qq_ws.QQWebSocketAdapter(ChannelConfig(channel_type="qq"))
    context = {"reply_metadata": {"qq_msg_id": "original", "qq_message_type": "group"}}
    for part in ("甲", "乙"):
        await adapter.send_stream_chunk("opaque", part, **context)
    assert [row["msg_seq"] for _, row in calls] == [1, 2]
    assert all(url.endswith("/v2/groups/opaque/messages") and row["msg_id"] == "original"
               for url, row in calls)


@pytest.mark.asyncio
async def testMqttWireHasExactlyOneEndEvenAfterExactFlush(manager, monkeypatch):
    from neurova.api.endpoints.channel_config import _create_adapter
    from neurova.channels import mqtt

    frames = []

    class Receipt:
        def __iter__(self):
            return iter((0, len(frames)))

        def wait_for_publish(self, timeout):
            self.completed = True

        def is_published(self):
            return self.completed

    class Client:
        def __init__(self, **kwargs):
            self.ready = False

        def connect(self, *args, **kwargs):
            return 0

        def loop_start(self):
            from threading import Timer
            Timer(0.05, self.accept).start()

        def accept(self):
            self.ready = True
            self.on_connect(self, None, None, 0)

        def loop_stop(self):
            self.ready = False

        def disconnect(self):
            self.ready = False

        def subscribe(self, *args, **kwargs):
            return 0, 1

        def is_connected(self):
            return self.ready

        def publish(self, topic, payload, qos, retain):
            frames.append((topic, json.loads(payload), qos, retain))
            return Receipt()

    monkeypatch.setattr(mqtt, "MQTT_AVAILABLE", True)
    monkeypatch.setattr(mqtt, "mqtt", SimpleNamespace(Client=Client, MQTT_ERR_SUCCESS=0), raising=False)
    adapter = _create_adapter("mqtt", ChannelConfig(
        channel_type="mqtt", extra={"host": "local", "stream_mode": True, "qos": 1,
                                      "publish_topic": "replies/{client_id}"},
    ))
    manager.register_adapter(adapter)
    assert await adapter.connect()
    sink = OutboundStreamSink(manager, channel_type="mqtt", chat_id="dev", flush_chars=1)
    sink.emit("content", "首段")
    for _ in range(100):
        if frames:
            break
        await asyncio.sleep(0.01)
    assert frames
    await sink.finish()
    await sink.finish()
    assert [row["content"] for _, row, _, _ in frames] == ["首段", ""]
    assert all((topic, qos, retain) == ("replies/dev", 1, False) for topic, _, qos, retain in frames)
    assert [row["metadata"]["stream_final"] for _, row, _, _ in frames] == [False, True]
    assert [row["metadata"]["stream_sequence"] for _, row, _, _ in frames] == [1, 2]
    assert len({row["metadata"]["stream_id"] for _, row, _, _ in frames}) == 1
    assert len({row["message_id"] for _, row, _, _ in frames if row["message_id"]}) == 2



@pytest.mark.asyncio
async def testNoBacklogOfTinyMessagesDuringSlowNetwork(manager):
    release = asyncio.Event()

    class Slow(_FakeAdapter):
        async def send_message(self, *args, **kwargs):
            mid = await super().send_message(*args, **kwargs)
            await release.wait()
            return mid

    adapter = Slow()
    manager.register_adapter(adapter)
    sink = OutboundStreamSink(manager, channel_type="feishu", chat_id="c", flush_chars=1)
    sink.emit("content", "首")
    await asyncio.wait_for(adapter.arrived.wait(), 1)
    for _ in range(100):
        sink.emit("content", "字")
    release.set()
    await sink.finish()
    assert [row[1] for row in adapter.sent] == ["首", "字" * 100]


@pytest.mark.asyncio
async def testMqttRetryPreservesStreamEnvelopeAndDoesNotLeakReplyMetadata(manager, monkeypatch):
    from neurova.channels.mqtt import MQTTAdapter

    attempts = []
    adapter = MQTTAdapter()

    async def connect():
        return True

    def publish(message):
        attempts.append(message)
        return len(attempts) not in (2, 3)

    monkeypatch.setattr(adapter, "connect", connect)
    monkeypatch.setattr(adapter, "_send_unified", publish)
    adapter.config.extra.update(stream_mode=True, stream_flush_chars=1)
    manager.register_adapter(adapter)
    install_channel_router(manager, lambda _: _StreamingAgent())
    await manager._dispatch_message(inbound("mqtt", private_note="internal"))
    assert [msg.content for msg in attempts] == ["甲", "乙", "乙", "乙"]
    assert [msg.metadata["stream_sequence"] for msg in attempts] == [1, 2, 2, 2]
    assert attempts[-1].metadata["stream_final"] is True
    assert len({msg.message_id for msg in attempts[1:]}) == 1
    assert all("reply_metadata" not in msg.metadata for msg in attempts)


@pytest.mark.asyncio
async def testNonStreamingShortCircuitStillUsesNormalSend(manager):
    adapter = _FakeAdapter()
    manager.register_adapter(adapter)

    class Command:
        async def chat(self, **kwargs):
            return {"text": "指令响应"}

    install_channel_router(manager, lambda _: Command())
    await manager._dispatch_message(inbound())
    assert [row[1] for row in adapter.sent] == ["指令响应"]
    assert "stream_id" not in adapter.sent[0][3]


@pytest.mark.asyncio
async def testEditFailureOnlySendsUnseenSuffixWithoutSecondMention(manager):
    class Denied(_FakeAdapter):
        streamEdits = True

        async def send_message(self, *args, **kwargs):
            mid = await super().send_message(*args, **kwargs)
            return None if kwargs.get("stream_message_id") else mid

    adapter = Denied()
    manager.register_adapter(adapter)
    install_channel_router(manager, lambda _: _StreamingAgent())
    await manager._dispatch_message(inbound())
    assert [row[1] for row in adapter.sent] == ["甲", "甲乙", "甲乙", "乙"]
    assert not adapter.sent[-1][3].get("at_user_id")
