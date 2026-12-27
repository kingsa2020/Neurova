"""钉钉 Webhook 入站与 Stream 入站同形：sessionWebhook 随消息元数据进入回发上下文。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time

from neurova.api.endpoints.channels import _handle_dingtalk_webhook
from neurova.channels.base import ChannelConfig
from neurova.channels.dingtalk import DingTalkAdapter


def testWebhookInboundCarriesSessionWebhookForReply():
    secret = "dt-secret-webhook-live"
    adapter = DingTalkAdapter(ChannelConfig(
        channel_type="dingtalk", app_id="k", app_secret=secret, use_stream=False,
    ))
    captured = []

    async def capture(event_type, message):
        captured.append((event_type, message))

    adapter._emit_event = capture
    ts = str(int(time.time() * 1000))
    digest = hmac.new(secret.encode(), f"{ts}\n{secret}".encode(), hashlib.sha256).digest()
    sign = base64.b64encode(digest).decode()
    body = json.dumps({
        "msgId": "m-1", "senderId": "ou_1", "senderNick": "U", "conversationId": "cid-1",
        "conversationType": "1", "msgtype": "text", "text": {"content": "你好"},
        "sessionWebhook": "http://127.0.0.1:9/reply",
    }).encode()

    result = asyncio.run(_handle_dingtalk_webhook(
        adapter, body, {}, {"timestamp": ts, "sign": sign}))
    assert result == {"errcode": 0}
    assert captured and captured[0][1].metadata.get("session_webhook") == "http://127.0.0.1:9/reply"
