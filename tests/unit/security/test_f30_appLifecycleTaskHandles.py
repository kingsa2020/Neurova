# -*- coding: utf-8 -*-
"""F-30：app_lifecycle 飞书 KB 同步/渠道 bootstrap/知识摄取排水任务句柄保存并在关停取消。"""
from __future__ import annotations

import asyncio

import pytest

from neurova.api import app_lifecycle as lifecycleModule
from neurova.api import app_state as appStateModule
from neurova.api.app import AppState


def testAppStateHasBackgroundTaskHandleFields():
    state = AppState()
    assert hasattr(state, "kbsync_task")
    assert hasattr(state, "channel_bootstrap_task")
    assert hasattr(state, "ingress_drain_task")


def testScheduleChannelBootstrapReturnsTask():
    async def scenario():
        state = AppState()
        task = appStateModule._schedule_channel_bootstrap(state)
        assert isinstance(task, asyncio.Task), "渠道 bootstrap create_task 返回值未返回"
        await task
        return task

    task = asyncio.run(scenario())
    assert task.done()


def testShutdownCancelsPendingBackgroundTasks():
    async def scenario():
        state = AppState()
        tasks = {}

        async def hang():
            await asyncio.sleep(3600)

        for field in ("kbsync_task", "channel_bootstrap_task", "ingress_drain_task"):
            task = asyncio.create_task(hang())
            setattr(state, field, task)
            tasks[field] = task
        try:
            await asyncio.wait_for(lifecycleModule._on_shutdown(state), timeout=10)
            return {name: task.cancelled() for name, task in tasks.items()}, state
        finally:
            for task in tasks.values():
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

    cancelled, state = asyncio.run(scenario())
    assert all(cancelled.values()), f"关停未取消后台任务: {cancelled}"
    assert state.kbsync_task is None
    assert state.channel_bootstrap_task is None
    assert state.ingress_drain_task is None
