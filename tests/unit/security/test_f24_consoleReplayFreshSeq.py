# -*- coding: utf-8 -*-
"""F-24：console_chat 重连重放 fresh 过滤应按最后已发送 seq，不得因缓冲裁剪重复重放。"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time

from starlette.requests import Request

from neurova.api.endpoints import console as consoleModule

CURRENT_USER = {"user_id": "u1", "tenant_id": "default", "role": "admin"}


def _make_request() -> Request:
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request({
        "type": "http", "method": "POST", "path": "/chat",
        "headers": [(b"content-type", b"application/json")],
    }, receive=receive)


def testReplayReconnectDoesNotDuplicateTrimmedBufferEvents(monkeypatch):
    # 模拟 MAX_BUFFERED_EVENTS 裁剪后最旧 seq=5（replay_from=0 与 tail 首事件不连续）
    consoleModule._replay_buffers["f24-s"] = {
        "events": [
            (5, {"type": "chunk", "content": "5"}),
            (6, {"type": "chunk", "content": "6"}),
            (7, {"type": "chunk", "content": "7"}),
        ],
        "next_seq": 8,
        "last_active": time.time(),
        "done": True,
    }
    monkeypatch.setattr(consoleModule, "_gate_agent_instance", lambda *a, **k: None)
    monkeypatch.setattr(consoleModule, "_establishRequestOwner", lambda *a, **k: None)

    class FakeRepo:
        pass

    monkeypatch.setattr(consoleModule, "get_session_repository", lambda: FakeRepo())

    async def _noop():
        return None

    monkeypatch.setattr(consoleModule, "_gc_replay_buffers", _noop)

    body = consoleModule.ChatRequest(
        message="hi", session_id="f24-s", stream=True, replay_from=0,
    )

    async def scenario():
        resp = await consoleModule.post_console_chat(body, _make_request(), current_user=CURRENT_USER)
        got = []
        with contextlib.suppress(BaseException):
            async for chunk in resp.body_iterator:
                for line in str(chunk).splitlines():
                    line = line.strip()
                    if line.startswith("data:"):
                        got.append(json.loads(line[5:].strip()).get("content"))
        return got

    try:
        got = asyncio.run(asyncio.wait_for(scenario(), timeout=3.0))
    finally:
        consoleModule._replay_buffers.pop("f24-s", None)

    assert got == ["5", "6", "7"], f"裁剪缓冲后已重放事件被重复发出: {got}"
