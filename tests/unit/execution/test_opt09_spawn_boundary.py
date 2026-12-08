"""OPT-09：进程创建本身也是异步边界，不能只下沉 communicate。"""
from __future__ import annotations

import asyncio
import time

import pytest

import neurova.execution_layers as layers
from neurova.execution_layers import DockerExecutor, LocalExecutor


class _SlowSpawnProcess:
    def __init__(self, cmd, **kwargs):
        time.sleep(0.25)
        self.returncode = 0

    def communicate(self, timeout=None):
        self.returncode = 0
        return b"ok", b""

    def kill(self):
        self.returncode = -9

    def terminate(self):
        self.returncode = -15


@pytest.mark.asyncio
@pytest.mark.parametrize("executorType", [LocalExecutor, DockerExecutor])
async def testProcessSpawnDoesNotBlockEventLoop(monkeypatch, executorType):
    # 执行层把 subprocess 别名成 `_subprocess`（`to_thread` 下沉后的形态棘轮口径）；
    # 行为判据跟着**实际取用点**打桩，不按旧模块属性名打。
    monkeypatch.setattr(layers._subprocess, "Popen", _SlowSpawnProcess)
    executor = executorType()
    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(heartbeat())
    try:
        result = await executor.exec("probe", timeout=2)
        advanced = ticks
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await executor.stop()

    assert result.success is True
    assert advanced >= 10, f"慢 Popen 构造期间事件循环只推进 {advanced} 次"
