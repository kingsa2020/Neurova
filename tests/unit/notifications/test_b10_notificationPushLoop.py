# -*- coding: utf-8 -*-
"""B10 余项：负一屏通知推送复用模块级事件循环线程，不再每条通知新建线程+event loop。

根因（2026-12-17 审计 B10）：`NotificationManager._schedule_negative_screen_push`
每次调用新建 daemon thread 与 asyncio.new_event_loop()，爆发通知时线程/循环/FD
持续累积。
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from neurova.notifications import manager as managerModule
from neurova.notifications.manager import Notification, NotificationManager


class _FakeConfigManager:
    def get_config(self, user_id):
        return SimpleNamespace(enabled=True, auth_code="auth", push_url="https://example.com/push")


class _FakePusher:
    def __init__(self):
        self.calls = []

    async def push_task(self, config, task_name, task_content, task_result):
        self.calls.append((config, task_name, task_content, task_result))
        return SimpleNamespace(success=True, task_id="task-1", error=None)


def _waitUntil(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def testNotificationPushReusesSingleLoopThread(tmp_path, monkeypatch):
    realNewLoop = asyncio.new_event_loop
    createdLoops = []

    def countingNewLoop():
        loop = realNewLoop()
        createdLoops.append(loop)
        return loop

    monkeypatch.setattr(asyncio, "new_event_loop", countingNewLoop)
    oldLoop = getattr(managerModule, "_PUSH_LOOP", None)
    monkeypatch.setattr(managerModule, "_PUSH_LOOP", None, raising=False)
    monkeypatch.setattr(managerModule, "_PUSH_LOOP_THREAD", None, raising=False)
    if oldLoop is not None and not oldLoop.is_closed():
        oldLoop.call_soon_threadsafe(oldLoop.stop)

    pusher = _FakePusher()
    manager = NotificationManager(
        negative_screen_config_manager=_FakeConfigManager(),
        negative_screen_pusher=pusher,
        storage_path=str(tmp_path / "notifications.json"),
    )
    callbacks = []
    manager.add_push_callback(lambda uid, result: callbacks.append((uid, result)))
    notifications = [
        Notification(notification_id=f"n{i}", user_id="u1", title=f"t{i}", message="m")
        for i in range(3)
    ]
    try:
        for n in notifications:
            manager._schedule_negative_screen_push("u1", n)

        assert _waitUntil(lambda: len(pusher.calls) == 3), f"推送未完成：{pusher.calls}"
        assert len(createdLoops) == 1, (
            f"每条通知都新建 event loop：{len(createdLoops)} 个")
        loop = getattr(managerModule, "_PUSH_LOOP", None)
        assert loop is not None and not loop.is_closed()
        assert getattr(managerModule, "_PUSH_LOOP_THREAD", None) is not None
        assert _waitUntil(lambda: len(callbacks) == 3)
        assert all(n.negative_screen_pushed is True for n in notifications)
    finally:
        loop = getattr(managerModule, "_PUSH_LOOP", None)
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
        monkeypatch.setattr(managerModule, "_PUSH_LOOP", None, raising=False)
        monkeypatch.setattr(managerModule, "_PUSH_LOOP_THREAD", None, raising=False)
