"""OPT-09：lifespan 中同步启动/关停与落盘调用必须下沉。"""
from __future__ import annotations

import ast
import asyncio
import inspect
import threading
import time

import pytest

import neurova.api.app as app_module
from neurova.api.app import AppState


def _callIsThreaded(tree: ast.AST, dottedName: str) -> bool:
    threaded = [
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "asyncio.to_thread"
    ]
    return any(dottedName in call for call in threaded)


@pytest.mark.parametrize(
    "functionName,dottedNames",
    [
        ("_on_startup", [
            "bootstrap_evolution_persistence",
            "app_state.startup_manager.start",
            "seed_short_drama_template",
            "NeurflowStorage",
            "init_scheduler",
            "get_scheduler",
            "ensure_scheduler_running",
            "install_llm_cost_store",
            "get_store",
        ]),
        ("_on_shutdown", [
            "flush_evolution_persistence",
            "get_scheduler().stop",
            "app_state.startup_manager.stop",
            "reset_quality_store",
        ]),
    ],
)
def testLifecycleBlockingCallsAreExplicitlyOffloaded(functionName, dottedNames):
    tree = ast.parse(inspect.getsource(getattr(app_module, functionName)))
    missing = [name for name in dottedNames if not _callIsThreaded(tree, name)]
    assert not missing, f"lifespan 同步阻塞调用未下沉: {missing}"


class _SlowManager:
    def __init__(self, calls):
        self.calls = calls

    def stop(self):
        time.sleep(0.12)
        self.calls.append(("manager", threading.get_ident()))


@pytest.mark.asyncio
async def testShutdownDiskWritesDoNotBlockEventLoop(monkeypatch):
    from neurova.collaborate.workflow import scheduler as scheduler_module
    from neurova.evolution import closed_loop as closed_loop_module
    import neurova.quality as quality_module

    calls = []
    mainThread = threading.get_ident()

    def slow(name):
        def run():
            time.sleep(0.12)
            calls.append((name, threading.get_ident()))
        return run

    monkeypatch.setattr(closed_loop_module, "flush_evolution_persistence", slow("evolution"))
    monkeypatch.setattr(scheduler_module, "get_scheduler", lambda: type(
        "SchedulerProbe", (), {"stop": staticmethod(slow("scheduler"))}
    )())
    monkeypatch.setattr(quality_module, "reset_quality_store", slow("quality"))

    state = AppState()
    state.startup_manager = _SlowManager(calls)
    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    task = asyncio.create_task(heartbeat())
    try:
        await app_module._on_shutdown(state)
        advanced = ticks
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert advanced >= 10, f"关停写盘阻塞事件循环：心跳只推进 {advanced} 次"
    assert {name for name, _ in calls} >= {"evolution", "scheduler", "quality"}
    assert all(threadId != mainThread for _, threadId in calls)
