# -*- coding: utf-8 -*-
"""将同步模型事件合并为有序的渠道回复，慢出口最多积压一份最新正文。"""
from __future__ import annotations

import asyncio
import math
import uuid
from typing import Any, Dict, Optional

from neurova.channels.access_policy import truthySetting
from neurova.channels.message_chunker import streamParts
from neurova.core.logger import get_logger

logger = get_logger(__name__)

DEFAULT_STREAM_FLUSH_CHARS = 64
DEFAULT_STREAM_FLUSH_INTERVAL = 0.25


def streamConfig(extra: Any) -> tuple[bool, int, float]:
    """出站独立于入站 use_stream，旧配置未显式开启时维持整条回发。"""
    cfg = extra if isinstance(extra, dict) else {}
    try:
        chars = max(1, int(cfg.get("stream_flush_chars", DEFAULT_STREAM_FLUSH_CHARS)))
    except (TypeError, ValueError, OverflowError):
        chars = DEFAULT_STREAM_FLUSH_CHARS
    try:
        interval = float(cfg.get("stream_flush_interval", DEFAULT_STREAM_FLUSH_INTERVAL))
    except (TypeError, ValueError, OverflowError):
        interval = DEFAULT_STREAM_FLUSH_INTERVAL
    if not math.isfinite(interval):
        interval = DEFAULT_STREAM_FLUSH_INTERVAL
    return truthySetting(cfg.get("stream_mode")), chars, max(0.01, interval)


class OutboundStreamSink:
    """每轮独占消息 ID 与发送游标。仅确认送达后推进游标，失败时只补发未送达的余文。"""

    def __init__(
        self, manager: Any, *, channel_type: str, chat_id: str,
        send_kwargs: Optional[Dict[str, Any]] = None, message_type: str = "text",
        flush_chars: int = DEFAULT_STREAM_FLUSH_CHARS,
        flush_interval: float = DEFAULT_STREAM_FLUSH_INTERVAL,
    ) -> None:
        self.manager = manager
        self.channel_type = channel_type
        self.chat_id = chat_id
        self.send_kwargs = dict(send_kwargs or {})
        self.message_type = message_type
        self.flush_chars = flush_chars
        self.flush_interval = flush_interval
        self.stream_id = uuid.uuid4().hex
        self.sequence = 0
        self.text = ""
        self.sent_text = ""
        self.failed = False
        self._adapter = manager.get_adapter(channel_type, agent_id=self.send_kwargs.get("agent_id", "default"))
        self._messageId = None
        self._pageStart = 0
        self._scheduled = 0
        self._nextSend = 0.0
        self._timer = None
        self._ready = asyncio.Event()
        self._closed = False
        self._consumer = asyncio.create_task(self._consume())

    @property
    def sent_any(self) -> bool:
        return bool(self.sent_text)

    def _cancelTimer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule(self) -> None:
        self._cancelTimer()
        self._scheduled = len(self.text)
        self._ready.set()

    def emit(self, event_type: str, data: Any = "") -> None:
        """第一段开始计时；后续 token 不推迟到期时间。重试时撤掉未发的旧稿。"""
        if self._closed:
            return
        if event_type == "retry" and isinstance(data, dict) and data.get("reset"):
            self._cancelTimer()
            self._scheduled = 0
            self.text = ""
            return
        if event_type != "content" or not isinstance(data, str) or not data:
            return
        self.text += data
        if self.failed or self._scheduled:
            return
        loop = asyncio.get_running_loop()
        delay = self._nextSend - loop.time()
        if len(self.text) - len(self.sent_text) >= self.flush_chars and delay <= 0:
            self._schedule()
        elif self._timer is None:
            self._timer = loop.call_later(max(self.flush_interval, delay), self._schedule)

    async def finish(self, finalText: str = "") -> None:
        """把定稿里仅在收尾才出现的内容一起发出。无正文事件时保留普通回复路径。"""
        if not self._closed:
            self._closed = True
            self._cancelTimer()
            if self.text and finalText and self.text.strip() != finalText.strip():
                if not finalText.startswith(self.text):
                    self._scheduled = 0
                self.text = finalText
            self._ready.set()
        await self._consumer

    async def abort(self) -> None:
        """取消和异常都不得继续投递排队中的草稿。"""
        self._closed = True
        self._cancelTimer()
        self._consumer.cancel()
        await asyncio.gather(self._consumer, return_exceptions=True)

    async def _consume(self) -> None:
        while True:
            await self._ready.wait()
            self._ready.clear()
            end, self._scheduled = self._scheduled, 0
            if end and not self.failed and (not self._closed or end < len(self.text)):
                limit = self._adapter.streamPreviewLimit
                if not limit or self.sequence < limit:
                    self._nextSend = asyncio.get_running_loop().time() + self._adapter.streamMinInterval
                    await self._deliver(self.text[:end], final=False)
            if self._closed:
                if self.text and not self.failed:
                    await self._deliver(self.text, final=True)
                if self.failed and self.sent_any:
                    # 同片重试耗尽后已落台账。停掉编辑，以新消息补余文；
                    # MQTT 重用未确认的序号，让消费方可去重。
                    self._messageId = None
                    self.sequence -= 1
                    await self._deliver(self.text, final=True)
                return
            # 发送期间新来的 token 合并投递，无需等待下一次 emit 才能唤醒。
            if self.text != self.sent_text and self.text and not self.failed and not self._scheduled:
                if self._adapter.streamPreviewLimit and self.sequence >= self._adapter.streamPreviewLimit:
                    continue
                if self._timer is None:
                    loop = asyncio.get_running_loop()
                    self._timer = loop.call_later(max(0, self._nextSend - loop.time()), self._schedule)

    async def _deliver(self, snapshot: str, *, final: bool) -> None:
        """可编辑出口仅重写最后一页，其余出口只下发增量。"""
        if snapshot == self.sent_text:
            if final and self._adapter.streamEndMarker:
                await self._send("", final=True)
            return
        if not snapshot.startswith(self.sent_text):
            # 模型重试或定稿改写。普通消息不可撤回，改发新稿；MQTT 通知消费方重置。
            if not self._messageId or not snapshot.startswith(self.sent_text[:self._pageStart]):
                self._messageId = None
                self._pageStart = 0
                self.sent_text = ""
                if self._adapter.streamEndMarker:
                    self.send_kwargs["stream_reset"] = True

        start = self._pageStart if self._messageId else len(self.sent_text)
        parts = streamParts(snapshot[start:], self.channel_type)
        for index, part in enumerate(parts):
            end = start + len(part)
            if snapshot[:end] != self.sent_text:
                mid = await self._send(part, final=final and index == len(parts) - 1)
                if mid is None:
                    return
                self.sent_text = snapshot[:end]
                self._pageStart = start
                self._messageId = mid if self._adapter.streamEdits else None
            start = end
            if index < len(parts) - 1:
                self._messageId = None

    async def _send(self, content: str, *, final: bool) -> Optional[str]:
        kwargs = dict(self.send_kwargs)
        if self._messageId:
            kwargs["stream_message_id"] = self._messageId
        if self.sent_text and (not self._messageId or self._pageStart):
            kwargs.pop("at_user_id", None)
        self.sequence += 1
        try:
            mid = await self.manager.send_stream_chunk(
                self.channel_type, self.chat_id, content, self.message_type,
                stream_id=self.stream_id, stream_sequence=self.sequence, stream_final=final, **kwargs,
            )
        except Exception as exc:
            logger.error("渠道流式投递异常（channel=%s, sequence=%d）：%s",
                         self.channel_type, self.sequence, type(exc).__name__)
            mid = None
        self.failed = mid is None
        if not self.failed:
            self.send_kwargs.pop("stream_reset", None)
        return mid
