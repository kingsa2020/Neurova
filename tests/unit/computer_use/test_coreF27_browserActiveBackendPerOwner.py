# -*- coding: utf-8 -*-
"""Core F-27：BrowserManager 活动后端按属主隔离，并发请求不串后端。"""
from __future__ import annotations

import pytest

from neurova.computer_use import guardrail
from neurova.computer_use.browser_contract import resolveBrowserOwnerKey
from neurova.computer_use.browser_manager import BrowserManager, BrowserResult
from neurova.core.identity_context import clear_request_user_id, set_request_user_id


class _Backend:
    _initialized = True

    def __init__(self, url):
        self._url = url

    async def navigate(self, url, generation=None):
        self._url = url
        return BrowserResult(success=True, url=url, generation=(generation or 0) + 1)

    def currentUrl(self):
        return self._url


@pytest.mark.asyncio
async def testActiveBackendIsPerOwner():
    bm = BrowserManager(config={})
    alice = _Backend("https://alice.example/a")
    bob = _Backend("https://bob.example/b")
    bm._backends["playwright"] = alice
    try:
        set_request_user_id("alice")
        await bm._get_backend()
        set_request_user_id("bob")
        # 模拟 bob 走自己的 camofox 池化后端
        bm._user_camofox_backends["user:bob"] = bob
        bm._activeByOwner["user:bob"] = bob
        assert guardrail.currentUrl(bm) == "https://bob.example/b"
        set_request_user_id("alice")
        assert guardrail.currentUrl(bm) == "https://alice.example/a", "属主切换后仍读到他人后端 URL"
    finally:
        clear_request_user_id()
        bm._activeByOwner.clear()


def testActiveBackendResolvesByOwnerKey():
    bm = BrowserManager(config={})
    a = _Backend("https://a")
    b = _Backend("https://b")
    bm._activeByOwner["user:alice"] = a
    bm._activeByOwner["user:bob"] = b
    set_request_user_id("alice")
    try:
        assert bm.activeBackend() is a
    finally:
        clear_request_user_id()
