# -*- coding: utf-8 -*-
"""渠道定稿广播标志判据。

`replyFinalSynced` 不得无条件置位：只在管线定稿广播成功（或路由补发成功）后为真；
显式 False 时路由调用回发路径补一条 AGENT_REPLY。缺省键保持既有行为（视为已同步）。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.channels import channel_router
from neurova.channels.base import ChannelMessage
from neurova.channels.manager import ChannelManager


class FakeAgent:
    def __init__(self, result):
        self.result = result

    async def chat(self, user_input, session_id=None, metadata=None, **kw):
        return self.result


class _Adapter:
    channel_type = "feishu"
    is_connected = True

    def __init__(self):
        self.config = SimpleNamespace(extra={})


def _msg():
    return ChannelMessage(
        channel_type="feishu", message_id="m1", sender_id="ou_9", sender_name="ou_9",
        content="嗨", chat_id="oc_1", chat_type="p2p",
        metadata={"agent_id": "default"},
    )


@pytest.fixture
def manager():
    ChannelManager._instance = None
    m = ChannelManager()
    m._adapters["feishu"] = _Adapter()
    yield m
    ChannelManager._instance = None


@pytest.mark.asyncio
async def test_routerFallsBackWhenFinalReplyNotSynced(manager, monkeypatch):
    calls = []

    async def fakeSync(chat_id, content, channel_type):
        calls.append((chat_id, content, channel_type))
        return True

    monkeypatch.setattr(manager, "_sync_reply_to_session", fakeSync)
    agent = FakeAgent({"text": "pong", "reply_final_synced": False})
    msg = _msg()
    out = await channel_router.make_handler(manager, lambda aid: agent)(msg)
    assert out == ["pong"]
    assert calls == [(manager.resolve_session_scope_id(msg), "pong", "feishu")]
    assert msg.replyFinalSynced is True


@pytest.mark.asyncio
async def test_routerKeepsUnsyncedWhenFallbackAlsoFails(manager, monkeypatch):
    async def fakeSync(chat_id, content, channel_type):
        return False

    monkeypatch.setattr(manager, "_sync_reply_to_session", fakeSync)
    agent = FakeAgent({"text": "pong", "reply_final_synced": False})
    msg = _msg()
    await channel_router.make_handler(manager, lambda aid: agent)(msg)
    assert msg.replyFinalSynced is False


@pytest.mark.asyncio
async def test_routerDoesNotFallbackWhenPipelineSyncedOrLegacy(manager, monkeypatch):
    calls = []

    async def fakeSync(chat_id, content, channel_type):
        calls.append((chat_id, content, channel_type))
        return True

    monkeypatch.setattr(manager, "_sync_reply_to_session", fakeSync)
    for result in ({"text": "pong", "reply_final_synced": True}, {"text": "pong"}):
        msg = _msg()
        await channel_router.make_handler(manager, lambda aid: FakeAgent(result))(msg)
        assert msg.replyFinalSynced is True
    assert calls == []


@pytest.mark.asyncio
async def test_sendReplyItemsPassesSyncReplyFromFlag(manager, monkeypatch):
    captured = []

    async def fakeSend(channel_type, chat_id, content, **kwargs):
        captured.append(kwargs.get("sync_reply"))
        return "mid"

    monkeypatch.setattr(manager, "send_message", fakeSend)
    msg = _msg()
    msg.replyFinalSynced = False
    await manager._sendReplyItems(msg, ["a"])
    msg.replyFinalSynced = True
    await manager._sendReplyItems(msg, ["b"])
    assert captured == [True, False]