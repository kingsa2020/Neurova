"""出站流式活体验证。真实入站队列、ChatPipeline 事件消费和本地 HTTP 回执。"""
import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web

from neurova.agent.chat_pipeline import ChatContext, ChatPipeline
from neurova.api.endpoints.channel_config import _create_adapter
from neurova.channels.base import ChannelConfig, ChannelEventType, ChannelMessage
from neurova.channels.channel_router import install_channel_router
from neurova.channels.manager import ChannelManager
from neurova.core import agent_run_store
from neurova.knowledge.foundation import knowledge_facts
from neurova.sync.session_sync_manager import EventType, get_session_sync_manager, reset_session_sync_manager


@pytest.mark.asyncio
async def testDingTalkReceivesBeforeModelCompletes(tmp_path, monkeypatch):
    """模型必须等到本地 HTTP 端收到首段才会继续产出，整条缓存必然超时。"""
    monkeypatch.setenv("NEUROVA_CHANNEL_INGRESS_DB", str(tmp_path / "ingress.db"))
    monkeypatch.setenv("NEUROVA_CHANNEL_OUTBOUND_LEDGER_DB", str(tmp_path / "outbound.db"))
    monkeypatch.setenv("NEUROVA_RUN_STORE_DB", str(tmp_path / "turns.db"))
    agent_run_store.reset_agent_run_store()
    reset_session_sync_manager()
    # 同步服务重建时，渠道侧延迟加载的引用也要一同隔离。
    monkeypatch.setattr("neurova.channels.manager._session_sync_manager", None)
    facts = knowledge_facts.KnowledgeFactStore(str(tmp_path / "facts.db"))
    monkeypatch.setattr(knowledge_facts, "get_knowledge_fact_store", lambda: facts)
    monkeypatch.setattr(ChannelManager, "_instance", None)
    manager = ChannelManager.get_instance()
    received = []
    first = asyncio.Event()

    async def accept(request):
        received.append(await request.json())
        first.set()
        return web.json_response({"errcode": 0, "messageId": str(len(received))})

    class LocalLoop:
        async def predict_step(self, *, stream, **kwargs):
            assert stream

            async def generate():
                yield {"type": "reasoning", "data": "内部"}
                yield {"type": "content", "data": "首段"}
                await asyncio.wait_for(first.wait(), timeout=5)
                yield {"type": "content", "data": "尾段"}
                yield {"type": "done", "finish_reason": "stop"}

            return generate()

    class LocalAgent:
        config = SimpleNamespace(agent_id="default")
        loop = LocalLoop()
        current_reasoning = ""

        def get_tool_messages_snapshot(self):
            return []

        async def chat(self, **kwargs):
            ctx = ChatContext(**kwargs)
            pipeline = ChatPipeline(self)
            ctx.reply = await pipeline._call_loop_stream(ctx, tools_for_llm=None)
            await pipeline._sync_final_reply(ctx)
            return {"text": ctx.reply}

    server = web.Application()
    server.router.add_post("/reply", accept)
    runner = web.AppRunner(server)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/reply"
        adapter = _create_adapter("dingtalk", ChannelConfig(
            channel_type="dingtalk", use_stream=False, extra={"stream_mode": True, "show_thinking": False},
        ))
        manager.register_adapter(adapter)
        install_channel_router(manager, lambda _: LocalAgent())
        message = ChannelMessage(
            channel_type="dingtalk", message_id="round-1", sender_id="sender", sender_name="sender",
            content="触发", chat_id="group", chat_type="group", metadata={"session_webhook": endpoint},
        )
        await adapter._emit_event(ChannelEventType.MESSAGE_RECEIVED, message)
        assert [body["text"]["content"] for body in received] == ["首段", "尾段"]
        assert received[0]["at"]["atUserIds"] == ["sender"] and "at" not in received[1]
        assert manager._get_outbound_ledger().queryFailures() == []
        scope = manager.resolve_session_scope_id(message)
        session = get_session_sync_manager().get_session_by_external_id(scope)
        assert [event.payload["content"] for event in session.history
                if event.event_type == EventType.AGENT_REPLY] == ["首段尾段"]
        print("HTTP 首段先于模型结束，正文顺序正确，群提醒 1 次，失败台账 0 条")
    finally:
        await runner.cleanup()
        await manager.stop()
        facts.close()
        reset_session_sync_manager()
        agent_run_store.reset_agent_run_store()



@pytest.mark.asyncio
async def testMqttWaitsForBrokerReceipt():
    """回环 MQTT 3.1.1 对端。延迟 PUBACK，验证 QoS 1 不能把本地入队算成送达。"""
    pytest.importorskip("paho.mqtt.client")
    from neurova.channels.mqtt import create_mqtt_adapter

    received = asyncio.Event()
    release = asyncio.Event()
    frames = []

    async def peer(reader, writer):
        async def packet():
            header = (await reader.readexactly(1))[0]
            length = 0
            for shift in range(0, 28, 7):
                size = (await reader.readexactly(1))[0]
                length |= (size & 127) << shift
                if size < 128:
                    break
            return header, await reader.readexactly(length)

        try:
            await packet()  # CONNECT
            writer.write(b"\x20\x02\x00\x00")
            await writer.drain()
            header, body = await packet()
            end = 2 + int.from_bytes(body[:2], "big")
            frames.append((header, body[2:end].decode(), body[end + 2:].decode()))
            received.set()
            await release.wait()
            writer.write(b"\x40\x02" + body[end:end + 2])
            await writer.drain()
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(peer, "127.0.0.1", 0) as broker:
        adapter = create_mqtt_adapter(
            host="127.0.0.1", port=broker.sockets[0].getsockname()[1],
            extra={"subscribe_topic": "", "qos": 1, "stream_mode": True},
        )
        try:
            assert await adapter.connect()
            task = asyncio.create_task(adapter.send_stream_chunk(
                "device", "正文", stream_id="round", stream_sequence=1, stream_final=True,
            ))
            await asyncio.wait_for(received.wait(), timeout=3)
            await asyncio.sleep(0.1)
            assert not task.done()
            release.set()
            assert await asyncio.wait_for(task, timeout=3) == "round:1"
            assert frames[0][:2] == (0x32, "client/device/down")
            frame = json.loads(frames[0][2])
            assert frame["content"] == "正文" and frame["metadata"]["stream_final"] is True
            print("MQTT 本地 QoS 1 发布成功，收到 PUBACK 后返回，结束帧已确认")
        finally:
            release.set()
            if received.is_set():
                await asyncio.gather(task, return_exceptions=True)
                await asyncio.sleep(0.05)
            await adapter.disconnect()
