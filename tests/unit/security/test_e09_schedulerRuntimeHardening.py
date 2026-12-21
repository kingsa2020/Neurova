# -*- coding: utf-8 -*-
"""E-09（统一内核版）：max_runs 生效、崩溃遗留 running 恢复、执行超时诚实失败。"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from neurova.agent.scheduler import (
    AutomationTask,
    ScheduleConfig,
    TaskRequest,
    TaskScheduler,
    TaskType,
    TriggerType,
    ensure_scheduler_running,
)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    import neurova.agent.scheduler as sched_mod

    path = tmp_path / "agent_scheduler_tasks.json"
    monkeypatch.setenv("NEUROVA_SCHEDULER_LEDGER", str(path))
    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    yield path
    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)


class _OkExecutor:
    async def validate(self, task):
        return True, None

    async def execute(self, task, execution):
        return {"success": True, "result": "ok"}


class _SlowExecutor:
    async def validate(self, task):
        return True, None

    async def execute(self, task, execution):
        await asyncio.sleep(2.0)
        return {"success": True}


@pytest.mark.asyncio
async def testMaxRunsStopsRecurringTask(ledger):
    scheduler = TaskScheduler()
    scheduler._executors[TaskType.AGENT] = _OkExecutor()
    task = AutomationTask(
        id="limited", name="limited", type=TaskType.AGENT,
        schedule=ScheduleConfig(type=TriggerType.INTERVAL, interval_seconds=60),
        request=TaskRequest(type=TaskType.AGENT, agent_id="agent-x", input={"message": "hi"}),
        max_runs=1,
    )
    assert scheduler.add_task(task) is True

    first = await scheduler.execute_task("limited")
    assert first is not None and first.status.value == "success"
    assert task.run_count == 1
    assert task.status == "completed"
    assert task.next_run_at is None
    assert task.enabled is False

    second = await scheduler.execute_task("limited")
    assert second is None, "达到 max_runs 后再次执行必须被拒"
    assert task.run_count == 1
    assert task.status == "completed"


def testOrphanedRunningRecoveredAtActivation(ledger):
    s1 = TaskScheduler()
    task = AutomationTask(
        id="orphan", name="running-at-crash", type=TaskType.AGENT,
        schedule=ScheduleConfig(type=TriggerType.INTERVAL, interval_seconds=60),
        request=TaskRequest(type=TaskType.AGENT, agent_id="agent-x", input={"message": "hi"}),
    )
    assert s1.add_task(task) is True
    task.status = "running"
    s1._save_tasks_ledger()

    TaskScheduler._instance = None
    s2 = TaskScheduler()
    recovered = s2.get_task("orphan")
    assert recovered is not None
    assert recovered.status == "failed", "崩溃遗留 running 任务启动后必须归一"
    assert recovered.last_error and ("restart" in recovered.last_error.lower()
                                     or "interrupt" in recovered.last_error.lower())
    persisted = json.loads(ledger.read_text(encoding="utf-8"))
    assert persisted["tasks"]["orphan"]["status"] == "failed"
    assert ensure_scheduler_running(s2) is False


@pytest.mark.asyncio
async def testHandlerTimeoutMarksFailed(ledger):
    scheduler = TaskScheduler()
    scheduler._executors[TaskType.AGENT] = _SlowExecutor()
    task = AutomationTask(
        id="hang", name="hang", type=TaskType.AGENT,
        request=TaskRequest(
            type=TaskType.AGENT, agent_id="agent-x", input={"message": "hi"}, timeout=0.2
        ),
    )
    assert scheduler.add_task(task) is True
    started = time.monotonic()
    execution = await asyncio.wait_for(scheduler.execute_task("hang"), timeout=2.0)
    elapsed = time.monotonic() - started

    assert execution is not None and execution.status.value == "timeout"
    assert task.status == "failed"
    assert task.last_error and "timed out" in task.last_error.lower()
    assert elapsed < 1.5, f"超时未生效，阻塞了 {elapsed:.2f}s"


def testScheduleApiModelsCarryMaxRuns():
    from pydantic import ValidationError

    from neurova.api.endpoints.scheduler import TaskCreate, TaskUpdate

    created = TaskCreate(name="n", action="send_message", max_runs=2)
    assert created.max_runs == 2
    assert TaskUpdate(max_runs=3).max_runs == 3
    with pytest.raises(ValidationError):
        TaskCreate(name="n", action="send_message", max_runs=0)
