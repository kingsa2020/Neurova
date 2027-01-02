# -*- coding: utf-8 -*-
"""实时回路 vs 回合式任务基准夹具（延迟/任务指标口径）测试。

红灯锚点：`neurova.computer_use.realtime_benchmark` 尚不存在。
"""
from __future__ import annotations

import asyncio
import time

import pytest


class _FakeExec:
    def __init__(self, delay=0.0):
        self.delay = delay
        self.calls = []

    async def execute(self, tool, params):
        self.calls.append((tool, params))
        if self.delay:
            await asyncio.sleep(self.delay)
        return {
            "success": True,
            "action_result": {"effect": "confirmed"},
            "echo": params,
        }


@pytest.mark.asyncio
async def testTurnBasedBenchmarkMetrics():
    from neurova.computer_use.realtime_benchmark import runTurnBasedBenchmark

    executor = _FakeExec(delay=0.01)
    steps = [
        {"tool": "computer_type", "params": {"text": "a"}},
        {"tool": "computer_type", "params": {"text": "b"}},
    ]
    report = await runTurnBasedBenchmark(
        executor, steps, modelLatencyMs=20.0, name="turn-baseline",
    )
    assert report["mode"] == "turn_based"
    assert report["actions_completed"] == 2
    assert report["actions_total"] == 2
    assert report["task_completed"] is True
    assert report["first_action_ms"] >= 15.0
    assert report["total_ms"] >= 40.0
    assert report["action_latency_ms"]["count"] == 2
    assert report["action_latency_ms"]["p50"] >= 9.0
    assert executor.calls == [(s["tool"], s["params"]) for s in steps]


@pytest.mark.asyncio
async def testRealtimeBenchmarkUsesProviderPumpAndMeasuresFirstAction():
    from neurova.computer_use.realtime_benchmark import runRealtimeBenchmark
    from neurova.computer_use.realtime_session import LocalDuplexProvider, RealtimeSession
    from neurova.computer_use.scoped_state import SessionScope

    class _TriggerProvider(LocalDuplexProvider):
        def sendText(self, text):
            self.queueAction("computer_type", {"text": text})
            return super().sendText(text)

    class _FakeRuntime:
        def __init__(self, session):
            self.session = session
            self.started = True

        def status(self):
            return self.session.status()

    provider = _TriggerProvider()
    dispatched = []

    async def dispatcher(tool, params):
        dispatched.append((tool, params))
        await asyncio.sleep(0.005)
        return {"success": True, "action_result": {"effect": "unverifiable"}}

    session = RealtimeSession(
        SessionScope("t1", "s-bench"), provider=provider, actionDispatcher=dispatcher,
    )
    session.start()
    runtime = _FakeRuntime(session)
    report = await runRealtimeBenchmark(
        runtime, promptText="输入 hello", expectedActions=1, timeoutSeconds=3.0,
    )
    assert report["mode"] == "realtime"
    assert report["task_completed"] is True
    assert report["actions_completed"] == 1
    assert report["first_action_ms"] >= 0.0
    assert report["total_ms"] >= report["first_action_ms"]
    assert dispatched == [("computer_type", {"text": "输入 hello"})]
    assert report["slo"]["actions"]["dispatched"] >= 1
    session.stop("done")


def testCompareBenchmarkReportsSafe():
    from neurova.computer_use.realtime_benchmark import compareBenchmarkReports

    turn = {"first_action_ms": 200.0, "total_ms": 1000.0, "actions_completed": 1,
            "actions_total": 1, "task_completed": True}
    real = {"first_action_ms": 50.0, "total_ms": 250.0, "actions_completed": 1,
            "actions_total": 1, "task_completed": True}
    cmp = compareBenchmarkReports(turn, real)
    assert cmp["total_speedup"] == 4.0
    assert cmp["first_action_speedup"] == 4.0
    assert cmp["task_completion_parity"] is True
    bad = compareBenchmarkReports(turn, {"first_action_ms": 0, "total_ms": 0,
                                         "actions_completed": 0, "actions_total": 1,
                                         "task_completed": False})
    assert bad["total_speedup"] is None or isinstance(bad["total_speedup"], float)
    assert bad["task_completion_parity"] is False
