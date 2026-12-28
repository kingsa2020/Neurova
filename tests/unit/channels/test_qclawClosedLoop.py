# -*- coding: utf-8 -*-
"""QClaw 闭环：工厂创建、入站验签投递、出站媒体、绑定与 token 缓存清理。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from neurova.auth import qclaw_binding_model as binding_mod
from neurova.channels import qclaw as qclaw_mod
from neurova.channels import qclaw_service as service_mod
from neurova.channels.base import ChannelConfig, ChannelEventType, ChannelMessage
from neurova.channels.models import ContentType, UnifiedMessage
from neurova.channels.qclaw import QClawAdapter
from neurova.channels.qclaw_service import QClawService
from neurova.api.endpoints import channel_config, channels as channels_endpoint


_COMMON_EXTRA = {
    "bot_prefix": "@nv",
    "show_tool_messages": True,
    "show_thinking": False,
    "private_chat_strategy": "closed",
    "group_chat_strategy": "whitelist",
    "require_mention": True,
    "whitelist_users": "u1,u2",
}


class _FakeService:
    def __init__(self):
        self.calls = []

    def get_access_token(self, appId, appSecret):
        self.calls.append(("token", appId))
        return "tok"


def testQClawFactoryCreatesAdapterWithCommonPolicies():
    adapter = channel_config._create_adapter(
        "qclaw",
        ChannelConfig(
            channel_type="qclaw",
            app_id="app-1",
            app_secret="sec-1",
            webhook_token="hook-secret",
            extra=dict(_COMMON_EXTRA),
        ),
    )
    assert isinstance(adapter, QClawAdapter)
    assert adapter.inboundSupported is True
    assert adapter.config.extra.get("bot_prefix") == "@nv"
    assert adapter.private_chat_strategy == "closed"
    assert adapter.group_chat_strategy == "whitelist"
    assert adapter.require_mention is True
    assert adapter.whitelist_users == ["u1", "u2"]

    from neurova.channels.channel_router import _channel_cfg

    class _Manager:
        def get_adapter(self, channelType, agent_id="default"):
            return adapter if channelType == "qclaw" else None

    view = _channel_cfg(_Manager(), "qclaw", "default")
    assert view.get("private_chat_strategy") == "closed"
    assert view.get("group_chat_strategy") == "whitelist"
    assert view.get("require_mention") is True


@pytest.mark.asyncio
async def testQClawInboundWiredStatusConnectedAfterAuth(monkeypatch):
    adapter = QClawAdapter(ChannelConfig(
        channel_type="qclaw", app_id="app", app_secret="secret", webhook_token="hook"
    ))
    fake = _FakeService()
    monkeypatch.setattr(qclaw_mod, "get_qclaw_service", lambda: fake)

    assert await adapter.connect() is True
    status = adapter.connectionStatus()
    assert status["transport_connected"] is True
    assert status["connected"] is True
    assert status["status"] == "connected"
    assert status["inbound_supported"] is True
    assert status["inbound_reason"] == ""
    assert fake.calls == [("token", "app")]


@pytest.mark.asyncio
async def testQClawWebhookRejectsBadTokenAndDeliversMessage():
    adapter = QClawAdapter(ChannelConfig(
        channel_type="qclaw", app_id="app", app_secret="secret", webhook_token="hook-secret"
    ))
    payload = {
        "message_id": "m1",
        "chat_id": "chat-1",
        "from": {"id": "u1", "name": "Alice"},
        "content": "hello",
        "type": "text",
    }
    body = json.dumps(payload).encode("utf-8")
    events = []

    async def callback(eventType, message):
        events.append((eventType, message))

    adapter.set_event_callback(callback)

    with pytest.raises(ValueError):
        await channels_endpoint._handle_qclaw_webhook(adapter, body, {}, {})
    with pytest.raises(ValueError):
        await channels_endpoint._handle_qclaw_webhook(
            adapter, body, {}, {"x-qclaw-webhook-token": "wrong"}
        )

    bare = QClawAdapter(ChannelConfig(channel_type="qclaw"))
    with pytest.raises(ValueError):
        await channels_endpoint._handle_qclaw_webhook(
            bare, body, {}, {"x-qclaw-webhook-token": "anything"}
        )

    result = await channels_endpoint._handle_qclaw_webhook(
        adapter, body, {}, {"x-qclaw-webhook-token": "hook-secret"}
    )
    assert result == {"code": 0}
    assert len(events) == 1
    eventType, message = events[0]
    assert eventType == ChannelEventType.MESSAGE_RECEIVED
    assert isinstance(message, ChannelMessage)
    assert message.channel_type == "qclaw"
    assert message.message_id == "m1"
    assert message.sender_id == "u1"
    assert message.sender_name == "Alice"
    assert message.chat_id == "chat-1"
    assert message.content == "hello"

    # 查询参数同样承载 webhook token
    events.clear()
    result = await channels_endpoint._handle_qclaw_webhook(
        adapter, body, {"webhook_token": "hook-secret"}, {}
    )
    assert result == {"code": 0}
    assert len(events) == 1


def testQClawInboundCredentialPredicateMatchesInstanceToken():
    adapter = QClawAdapter(ChannelConfig(
        channel_type="qclaw", app_id="app", app_secret="secret", webhook_token="hook-secret"
    ))
    ok = channels_endpoint.inboundCredentialPredicate(
        "qclaw", b"{}", {}, {"x-qclaw-webhook-token": "hook-secret"}
    )
    bad = channels_endpoint.inboundCredentialPredicate(
        "qclaw", b"{}", {}, {"x-qclaw-webhook-token": "wrong"}
    )
    assert ok is not None and bad is not None
    assert ok(adapter) is True
    assert bad(adapter) is False


@pytest.mark.asyncio
async def testQClawWebhookRouteDispatchesToAdapter(monkeypatch):
    from starlette.requests import Request

    adapter = QClawAdapter(ChannelConfig(
        channel_type="qclaw", app_id="app", app_secret="secret", webhook_token="hook-secret"
    ))
    events = []

    async def callback(eventType, message):
        events.append(message)

    adapter.set_event_callback(callback)
    payload = {
        "message_id": "m2",
        "chat_id": "chat-2",
        "from": {"id": "u2"},
        "content": "via route",
        "type": "text",
    }
    body = json.dumps(payload).encode("utf-8")

    class _Manager:
        def resolveInboundAdapter(self, channelType, authenticator):
            assert channelType == "qclaw"
            assert authenticator is not None
            assert authenticator(adapter) is True
            return adapter, ""

    monkeypatch.setattr(channels_endpoint, "get_channel_manager", lambda: _Manager())

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/channel-adapters/qclaw/webhook",
            "headers": [(b"x-qclaw-webhook-token", b"hook-secret")],
            "query_string": b"",
        },
        receive,
    )
    result = await channels_endpoint.handle_webhook("qclaw", request)
    assert result == {"code": 0}
    assert len(events) == 1
    assert events[0].content == "via route"


def testQClawServiceSendMediaUsesConfiguredEndpoint(monkeypatch):
    monkeypatch.setattr(service_mod, "QClawBindingModel", lambda *a, **k: object())
    monkeypatch.setenv("NEUROVA_QCLAW_MEDIA_ENDPOINT", "/custom/media")
    captured = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"common": {"code": 0}, "data": {"message_id": "M1"}}

    def fakePost(url, **kwargs):
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        captured["headers"] = kwargs.get("headers")
        return _Resp()

    monkeypatch.setattr(service_mod.requests, "post", fakePost)
    service = QClawService(api_base="http://qclaw.invalid")
    monkeypatch.setattr(service, "get_access_token", lambda *a, **k: "tok")

    out = service.send_media("app", "sec", "chat-1", "image", "https://x/i.png", "cap")
    assert out == {"success": True, "message_id": "M1"}
    assert captured["url"] == "http://qclaw.invalid/custom/media"
    assert captured["json"] == {
        "chat_id": "chat-1",
        "media_type": "image",
        "file_url": "https://x/i.png",
        "caption": "cap",
    }
    assert captured["headers"]["Authorization"] == "Bearer tok"


def testQClawAdapterMediaSendDelegatesToService(monkeypatch):
    adapter = QClawAdapter(ChannelConfig(
        channel_type="qclaw", app_id="app", app_secret="secret"
    ))
    seen = {}

    class _Service:
        def send_media(self, **kwargs):
            seen.update(kwargs)
            return {"success": True, "message_id": "M2"}

    adapter.qclaw_service = _Service()
    message = UnifiedMessage(
        message_id="m3",
        channel=adapter.channel,
        chat_id="chat-1",
        user_id="u1",
        agent_id="default",
        content="caption",
        content_type=ContentType.IMAGE,
        timestamp=datetime.now(),
        file_url="https://x/i.png",
        metadata={"chat_id": "chat-1"},
    )
    assert adapter.send_message_sync(message) is True
    assert seen["chat_id"] == "chat-1"
    assert seen["file_url"] == "https://x/i.png"
    assert seen["media_type"] == "image"
    assert seen.get("caption") == "caption"


def testQClawDeleteBindingClearsTokenCache(tmp_path, monkeypatch):
    monkeypatch.setattr(binding_mod, "_resolve_default_encryption_key", lambda: "k" * 32)
    model = binding_mod.QClawBindingModel(db_path=str(tmp_path / "qclaw.db"))
    model._init_db()
    binding = model.create_binding("n1", "u1", "app-x", "secret")
    monkeypatch.setattr(service_mod, "QClawBindingModel", lambda *a, **k: model)
    service = QClawService(api_base="http://qclaw.invalid")
    service.token_cache["app-x"] = {
        "token": "cached",
        "expires_at": datetime.now() + timedelta(hours=1),
    }

    service.delete_binding(binding.id)
    assert "app-x" not in service.token_cache
    assert model.get_binding_by_id(binding.id).status == "deleted"
