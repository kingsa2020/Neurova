# -*- coding: utf-8 -*-
"""R4 日志隐私根修：用户输入/转写/渠道消息原文不再进 INFO/DEBUG 日志。

红灯锚点（实现前应失败）：
- `neurova.core.logger.summarizeTextForLog` 尚不存在；
- `agent_core.py` 的 ASR 转写/收到消息/收到用户输入日志直接截取原文前 50/100 字；
- `channels/xiaoyi.py` 与 `channels/mqtt.py` 直接打印消息原文前缀。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def testSummarizeTextForLogNoRawText():
    from neurova.core.logger import summarizeTextForLog

    secret = "SECRET-USER-TEXT-R4-123456"
    out = summarizeTextForLog(secret)
    assert secret not in out
    assert "SECRET-" not in out
    assert f"chars={len(secret)}" in out
    assert "sha256=" in out
    assert summarizeTextForLog(secret) == out
    assert summarizeTextForLog("other text") != out
    assert summarizeTextForLog("") == "<empty>"
    assert summarizeTextForLog(None) == "<empty>"
    assert "chars=" in summarizeTextForLog("   ")


def testAgentProcessMessageLogsNoRawContent(caplog):
    from neurova.agent_core import Agent

    secret = "SECRET-AGENT-MESSAGE-R4-987654"

    class _Router:
        async def route(self, message):
            return SimpleNamespace(message_type=SimpleNamespace(value="chat"), success=True)

    agent = Agent.__new__(Agent)
    agent.config = SimpleNamespace(name="test-agent")
    agent._router = _Router()
    agent._skill_registry = None
    with caplog.at_level(logging.INFO):
        result = asyncio.run(agent.process_message(secret, sender="user"))
    assert result.success is True
    assert "收到消息" in caplog.text
    assert secret not in caplog.text
    assert "SECRET-" not in caplog.text
    assert "chars=" in caplog.text and "sha256=" in caplog.text


def testXiaoyiAdapterLogsNoRawContent(caplog):
    from neurova.channels.xiaoyi import XiaoYiAdapter

    secret = "SECRET-XIAOYI-CONTENT-R4-555"
    adapter = XiaoYiAdapter()
    adapter.authenticated = True
    adapter._connected = False
    adapter.ws = None
    received = []

    async def _onMessage(content, meta):
        received.append((content, meta))

    adapter.on_message = _onMessage
    with caplog.at_level(logging.INFO):
        sent = asyncio.run(adapter.send_message("chat-1", secret))
        assert sent is None
        asyncio.run(adapter._handle_message({
            "type": "message", "content": secret, "session_id": "s1",
        }))
    assert received and received[0][0] == secret
    assert "小艺未连接" in caplog.text and "小艺收到消息" in caplog.text
    assert secret not in caplog.text
    assert "SECRET-" not in caplog.text
    assert "chars=" in caplog.text and "sha256=" in caplog.text


def testLogSitesUseSummaryNotRawSlices():
    agentCore = (REPO_ROOT / "neurova" / "agent_core.py").read_text(encoding="utf-8")
    xiaoyi = (REPO_ROOT / "neurova" / "channels" / "xiaoyi.py").read_text(encoding="utf-8")
    mqtt = (REPO_ROOT / "neurova" / "channels" / "mqtt.py").read_text(encoding="utf-8")

    for source, patterns in (
        (agentCore, ("transcribed_text[:100]", "user_input[:50]", "content[:50]")),
        (xiaoyi, ("str(content)[:50]", "logger.info(\"小艺收到消息: %s\", content)")),
        (mqtt, ("payload[:100]",)),
    ):
        for pattern in patterns:
            assert pattern not in source, f"日志仍输出原文片段: {pattern}"
    assert "summarizeTextForLog(" in agentCore
    assert "summarizeTextForLog(" in xiaoyi
    assert "summarizeTextForLog(" in mqtt
