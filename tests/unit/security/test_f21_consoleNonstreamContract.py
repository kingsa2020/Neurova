# -*- coding: utf-8 -*-
"""F-21：console_chat 非流式分支与流式同源 metadata/model/附件，并返回 reasoning/tool_messages；
异常显式失败（不再把错误文本包成 code=0 成功）。

根因：
- 非流式分支 `agent.chat(body.message, stream=False, session_id=session_id)` 未传
  metadata/model/attachments，且把返回的 reasoning/tool_messages 丢弃；
- `except Exception` 把 reply 写成 "Error: ..." 后仍回 code=0 HTTP 200。
"""
from __future__ import annotations

import asyncio
import typing

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from neurova.api.endpoints import console as console_module


def _make_request() -> Request:
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request({
        "type": "http", "method": "POST", "path": "/chat",
        "headers": [(b"content-type", b"application/json")],
    }, receive=receive)


class FakeRepo:
    def create_session(self, agent_id="", user_id="", title="新对话", config=None):
        return "sess-ns"


class RecordingAgent:
    def __init__(self):
        self.chat_kwargs: dict = {}
        self.chat_message = None

    async def chat(self, message, **kwargs):
        self.chat_message = message
        self.chat_kwargs = dict(kwargs)
        return {
            "text": "答复正文",
            "reasoning": "思考片段",
            "tool_messages": [{"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]}],
        }


class BoomAgent:
    async def chat(self, message, **kwargs):
        raise RuntimeError("llm down ns")


def _patch(monkeypatch, agent):
    monkeypatch.setattr(console_module, "_get_user_id", lambda request, current_user=None: "u1")
    monkeypatch.setattr(console_module, "get_session_repository", lambda: FakeRepo())
    monkeypatch.setattr(console_module, "get_agent_instance", lambda agent_id="": agent)
    return agent


def testNonstreamCarriesMetadataModelAttachmentsAndReasoning(monkeypatch):
    agent = _patch(monkeypatch, RecordingAgent())
    monkeypatch.setattr(
        console_module, "attach_files",
        lambda fileIds, userId: [{"file_id": "f1", "name": "a.txt"}] if fileIds else [],
    )
    body = console_module.ChatRequest(
        message="你好", session_id="ns-1", stream=False, model="m-x",
        file_ids=["f1"], build_session_id="b-1", thinking_effort="deep",
        thinking_enabled=True, thinking_budget=128, client_timestamp="2026-01-01T00:00:00Z",
    )
    user = {"user_id": "u1", "username": "u1", "role": "admin", "tenant_id": "t1",
            "neuserid": "u1"}

    result = asyncio.run(console_module.post_console_chat(body, _make_request(), user))

    assert agent.chat_kwargs.get("stream") is False
    assert agent.chat_kwargs.get("model") == "m-x", "非流式漏传 model"
    metadata = agent.chat_kwargs.get("metadata") or {}
    assert metadata.get("user_id") == "u1"
    assert metadata.get("tenant_id") == "t1"
    assert metadata.get("build_session_id") == "b-1"
    assert metadata.get("thinking_effort") == "deep"
    assert metadata.get("thinking_enabled") is True
    assert metadata.get("thinking_budget") == 128
    assert metadata.get("client_timestamp") == "2026-01-01T00:00:00Z"
    assert metadata.get("attachments") == [{"file_id": "f1", "name": "a.txt"}], "非流式漏传附件"

    assert result["code"] == 0
    data = result["data"]
    assert data["reply"] == "答复正文" and data["response"] == "答复正文"
    assert data["reasoning"] == "思考片段", "非流式响应缺失 reasoning"
    assert isinstance(data["tool_messages"], list) and data["tool_messages"]
    assert data["session_id"] == "ns-1"


def testNonstreamExceptionIsExplicitFailure(monkeypatch):
    _patch(monkeypatch, BoomAgent())
    body = console_module.ChatRequest(message="hi", session_id="ns-err", stream=False)
    user = {"user_id": "u1", "username": "u1", "role": "admin", "neuserid": "u1"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(console_module.post_console_chat(body, _make_request(), user))
    assert exc.value.status_code >= 500
    assert "llm down ns" in str(exc.value.detail)
