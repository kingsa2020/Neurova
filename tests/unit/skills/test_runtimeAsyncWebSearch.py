# -*- coding: utf-8 -*-
"""E03：WebSearchSkill 回退检索的阻塞 urlopen 不得卡住事件循环。"""

from __future__ import annotations

import asyncio
import time
import urllib.request

from neurova.skills.runtime import WebSearchSkill


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return b"<div>hello neurova</div>"


def testWebSearchDoesNotBlockEventLoop(monkeypatch):
    def slowUrlopen(req, timeout=10):
        time.sleep(0.15)
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", slowUrlopen)

    async def scenario():
        skill = WebSearchSkill()
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        task = asyncio.create_task(heartbeat())
        try:
            results = await skill._search_web("neurova", {})
        finally:
            task.cancel()
        return ticks, results

    ticks, results = asyncio.run(scenario())
    assert results and results[0]["query"] == "neurova"
    assert ticks >= 4, f"同步 urlopen 阻塞事件循环：150ms 内只触发 {ticks} 次心跳"
