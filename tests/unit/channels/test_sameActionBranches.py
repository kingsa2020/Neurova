# -*- coding: utf-8 -*-
"""R02：渠道配置更新与 Telegram 分发折叠同效分支，保留既有外部行为。"""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

from neurova.channels import ContentType
from neurova.channels import base as base_module
from neurova.channels import telegram_sender as telegram_module
from neurova.channels.base import ChannelAdapter, ChannelConfig
from neurova.channels.telegram_sender import TelegramSenderMixin


class _ProbeAdapter(ChannelAdapter):
    def __init__(self, config: ChannelConfig):
        super().__init__(config)

    async def connect(self) -> bool:
        self._connected = True
        return True

    async def disconnect(self) -> None:
        self._connected = False

    async def send_message(self, chat_id: str, content: str, message_type: str = "text", **kwargs) -> str:
        return f"msg_{chat_id}"


def _classMethod(path: str, className: str, methodName: str):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == className)
    return next(
        node for node in cls.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == methodName
    )


def testChannelUpdateConfigHasNoRedundantElifBranch():
    func = _classMethod(base_module.__file__, "ChannelAdapter", "update_config")
    nestedElif = [
        ast.unparse(node.test)
        for node in ast.walk(func)
        if isinstance(node, ast.If) and any(isinstance(stmt, ast.If) for stmt in node.orelse)
    ]
    assert nestedElif == [], (
        f"update_config 不应再有与 else 同效的 elif 分支，实际 {nestedElif}"
    )


def testChannelUpdateConfigPreservesKnownAndExtraSemantics():
    config = ChannelConfig(channel_type="probe", extra={"show_tool_messages": False, "mode": "old"})
    adapter = _ProbeAdapter(config)

    adapter.update_config({"enabled": False, "show_tool_messages": True, "mode": "new", "new_flag": 7})

    assert adapter.config.enabled is False
    assert adapter.config.extra["show_tool_messages"] is True
    assert adapter.config.extra["mode"] == "new"
    assert adapter.config.extra["new_flag"] == 7


def testTelegramDispatchHasNoRedundantCardBranch():
    func = _classMethod(telegram_module.__file__, "TelegramSenderMixin", "_dispatch_message")
    cardTests = [
        ast.unparse(node.test)
        for node in ast.walk(func)
        if isinstance(node, ast.If) and "CARD" in ast.unparse(node.test)
    ]
    assert cardTests == [], f"Telegram CARD 与默认分支同发文本，不应保留单独分支：{cardTests}"


def testTelegramCardAndUnknownContentStillSendText():
    class _Sender:
        show_typing = False

        def __init__(self):
            self.sent = []

        def _send_text_message(self, chat_id, content):
            self.sent.append((chat_id, content))
            return True

    sender = _Sender()
    card = SimpleNamespace(chat_id="c1", content="卡片正文", content_type=ContentType.CARD, file_url=None)
    unknown = SimpleNamespace(chat_id="c2", content="兜底正文", content_type=object(), file_url=None)

    assert TelegramSenderMixin._dispatch_message(sender, card) is True
    assert TelegramSenderMixin._dispatch_message(sender, unknown) is True
    assert sender.sent == [("c1", "卡片正文"), ("c2", "兜底正文")]
