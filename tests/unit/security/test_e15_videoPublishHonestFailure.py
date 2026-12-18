# -*- coding: utf-8 -*-
"""E-15：exec_video_publish 发布失败不得伪造 success/published 假链接；成功时取真实 url。"""
from __future__ import annotations

import asyncio

from neurova.collaboration.neurflow import drama_nodes


def testPublishFailureIsHonestFailedWithoutFakeLink(monkeypatch):
    class FailingClient:
        async def publish(self, **kwargs):
            return {"status": "failed", "error": "未配置 access_token"}

    monkeypatch.setattr(drama_nodes, "PublishPlatformClient", FailingClient)
    result = asyncio.run(drama_nodes.exec_video_publish(
        {"platform": "douyin", "title": "t", "tags": "a,b"}, {},
    ))
    assert result["status"] == "failed", f"发布失败仍回成功: {result}"
    assert "未配置 access_token" in str(result.get("error", ""))
    output = result.get("output")
    assert not output or "publish_url" not in output
    assert not output or "url" not in output


def testPublishExceptionIsHonestFailed(monkeypatch):
    class BoomClient:
        async def publish(self, **kwargs):
            raise RuntimeError("network down")

    monkeypatch.setattr(drama_nodes, "PublishPlatformClient", BoomClient)
    result = asyncio.run(drama_nodes.exec_video_publish(
        {"platform": "tiktok", "title": "t"}, {},
    ))
    assert result["status"] == "failed"
    assert "network down" in str(result.get("error", ""))


def testPublishSuccessUsesRealUrlFromOutput(monkeypatch):
    class GoodClient:
        async def publish(self, **kwargs):
            return {"status": "success", "output": {"url": "https://real.example/v/1"}}

    monkeypatch.setattr(drama_nodes, "PublishPlatformClient", GoodClient)
    result = asyncio.run(drama_nodes.exec_video_publish(
        {"platform": "douyin", "title": "t", "video": "https://v.example/a.mp4"}, {},
    ))
    assert result["status"] == "success"
    assert result["output"]["publish_url"] == "https://real.example/v/1"
    assert result["output"]["publish_status"] == "published"
