# -*- coding: utf-8 -*-
"""C03：Agent 导入失败回滚必须把阻塞删除移出事件循环并以异步退避重试。

验收口径：
- `shutil.rmtree` 在受限工作线程执行，不占用事件循环线程；
- 退避用 `await asyncio.sleep`，且只在还有下一次重试时等待；
- 前两次失败、第三次成功可删净；三次全败保留目录并停止重试；
- 删除/退避期间同一事件循环的并发心跳仍能推进。
"""
from __future__ import annotations

import asyncio
import shutil
import threading
import time
from pathlib import Path

import pytest

from neurova.core.agent_workspaces import get_agent_root_dir


@pytest.fixture()
def isolatedAgentRoot(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NEUROVA_AGENT_WORKSPACES_DIR", str(tmp_path / "agent_workspaces"))
    from neurova.agent_config import reset_config_manager
    from neurova.api.endpoints import set_app_state

    reset_config_manager()
    set_app_state(None)
    yield tmp_path
    set_app_state(None)
    reset_config_manager()


def _seedAgentRoot(agent_id: str) -> Path:
    root = get_agent_root_dir(agent_id)
    root.mkdir(parents=True, exist_ok=True)
    (root / "workspace.txt").write_text("payload", encoding="utf-8")
    return root


def testRollbackOffloadsRemovalAndBacksOffAsynchronously(isolatedAgentRoot, monkeypatch):
    from neurova.api.endpoints import agent_package

    root = _seedAgentRoot("c03Retry")
    mainThreadId = threading.get_ident()
    workerThreadIds = []
    calls = []
    realRmtree = shutil.rmtree
    sleeps = []
    realSleep = asyncio.sleep

    def flakyRmtree(path, *args, **kwargs):
        calls.append(path)
        workerThreadIds.append(threading.get_ident())
        if len(calls) < 3:
            raise PermissionError("directory busy")
        return realRmtree(path, *args, **kwargs)

    async def recordingSleep(delay, *args, **kwargs):
        sleeps.append(delay)
        return await realSleep(0, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", flakyRmtree)
    monkeypatch.setattr(asyncio, "sleep", recordingSleep)

    asyncio.run(agent_package._rollback_imported_agent("c03Retry"))

    assert len(calls) == 3, f"应在第三次尝试成功，实际调用 {len(calls)} 次"
    assert all(threadId != mainThreadId for threadId in workerThreadIds), (
        f"rmtree 仍在事件循环线程执行：{workerThreadIds}"
    )
    assert not root.exists(), "前两次失败后第三次成功必须删净目录"
    assert sleeps == [0.25, 0.5], f"退避应只在有下一次重试时异步等待：{sleeps}"


def testRollbackStopsAfterAllAttemptsFailWithoutTrailingSleep(isolatedAgentRoot, monkeypatch):
    from neurova.api.endpoints import agent_package

    root = _seedAgentRoot("c03AllFail")
    calls = []
    sleeps = []
    realSleep = asyncio.sleep

    def alwaysFailingRmtree(path, *args, **kwargs):
        calls.append(path)
        raise PermissionError("still locked")

    async def recordingSleep(delay, *args, **kwargs):
        sleeps.append(delay)
        return await realSleep(0, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", alwaysFailingRmtree)
    monkeypatch.setattr(asyncio, "sleep", recordingSleep)

    asyncio.run(agent_package._rollback_imported_agent("c03AllFail"))

    assert len(calls) == 3, f"应最多尝试 3 次，实际 {len(calls)} 次"
    assert sleeps == [0.25, 0.5], f"末次失败后不得再延迟；实际 {sleeps}"
    assert root.exists(), "全败时目录必须保留且由日志点名，不得静默假装成功"


def testRollbackKeepsEventLoopHeartbeatAliveDuringBlockingRemoval(isolatedAgentRoot, monkeypatch):
    from neurova.api.endpoints import agent_package

    root = _seedAgentRoot("c03Heartbeat")
    calls = []
    realRmtree = shutil.rmtree

    def slowFlakyRmtree(path, *args, **kwargs):
        calls.append(path)
        time.sleep(0.15)
        if len(calls) < 3:
            raise PermissionError("slow lock")
        return realRmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", slowFlakyRmtree)

    async def scenario() -> int:
        ticks = 0
        done = asyncio.Event()

        async def heartbeat():
            nonlocal ticks
            while not done.is_set():
                ticks += 1
                await asyncio.sleep(0.02)

        heartbeatTask = asyncio.create_task(heartbeat())
        await asyncio.sleep(0)
        await agent_package._rollback_imported_agent("c03Heartbeat")
        done.set()
        await heartbeatTask
        return ticks

    ticks = asyncio.run(scenario())
    assert len(calls) == 3
    assert not root.exists()
    assert ticks >= 5, f"回滚删除/退避期间事件循环被阻塞，心跳仅推进 {ticks} 次"
