# -*- coding: utf-8 -*-
"""E-09：定时任务 max_runs 生效、崩溃遗留 running 恢复、handler 线程池派发与超时。"""
from __future__ import annotations

import json
import threading
import time

import pytest

from neurova.collaborate.workflow.scheduler import AgentScheduler, ensure_scheduler_running


@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_SCHEDULER_STORE", str(tmp_path / "sched.json"))
    AgentScheduler._instance = None
    s = AgentScheduler()
    yield s
    try:
        s._running = False
        s.stop()
    except Exception:
        pass
    AgentScheduler._instance = None


def testMaxRunsStopsRecurringTask(scheduler):
    calls = []
    scheduler.register_handler("noop", lambda task, ctx: calls.append(1))
    task = scheduler.schedule_task(
        name="limited", action="noop", interval_seconds=60, max_runs=1,
    )
    assert task.max_runs == 1
    task.next_run_at = time.time() - 1
    scheduler._execute_task(task)
    assert calls == [1], "max_runs=1 首次应正常执行"
    assert task.status in ("completed", "cancelled"), "达到 max_runs 不得再续排为 pending"
    assert task.next_run_at is None

    task.status = "pending"
    task.next_run_at = time.time() - 1
    scheduler._check_and_execute_tasks()
    assert calls == [1], "达到 max_runs 后再次到期不得执行"
    assert task.status == "cancelled"


def testOrphanedRunningRecoveredAtActivation(tmp_path, monkeypatch):
    store = tmp_path / "orphan.json"
    monkeypatch.setenv("NEUROVA_SCHEDULER_STORE", str(store))
    AgentScheduler._instance = None
    s1 = AgentScheduler()
    task = s1.schedule_task(name="running-at-crash", action="noop", interval_seconds=60)
    task.status = "running"
    s1._persist()
    AgentScheduler._instance = None
    try:
        s2 = AgentScheduler()
        assert ensure_scheduler_running(s2) is False
        recovered = s2.get_task(task.task_id)
        assert recovered.status == "failed", "崩溃遗留 running 任务启动后必须归一"
        assert recovered.last_error and ("restart" in recovered.last_error.lower()
                                         or "interrupt" in recovered.last_error.lower())
        persisted = json.loads(store.read_text(encoding="utf-8"))
        assert persisted[0]["status"] == "failed"
    finally:
        AgentScheduler._instance = None


def testBlockingHandlerDoesNotBlockSchedulerLoop(scheduler):
    gate = threading.Event()
    release = threading.Event()
    fast_done = threading.Event()

    def slow(task, ctx):
        gate.set()
        release.wait(3.0)
        return "slow"

    def fast(task, ctx):
        fast_done.set()
        return "fast"

    scheduler.register_handler("slow", slow)
    scheduler.register_handler("fast", fast)
    slow_task = scheduler.schedule_task(name="slow", action="slow")
    slow_task.scheduled_at = time.time() - 1
    fast_task = scheduler.schedule_task(name="fast", action="fast")
    fast_task.scheduled_at = time.time() - 1

    scheduler._running = True
    scheduler._scheduler_thread = threading.Thread(
        target=scheduler._scheduler_loop, daemon=True,
    )
    scheduler._scheduler_thread.start()
    try:
        assert gate.wait(2.0), "慢任务未启动"
        assert fast_done.wait(1.5), "慢 handler 阻塞了调度线程，后续到期任务无法派发"
    finally:
        release.set()
        scheduler._running = False
        if scheduler._scheduler_thread is not None:
            scheduler._scheduler_thread.join(timeout=3.0)
            scheduler._scheduler_thread = None


def testScheduleApiModelsCarryMaxRuns():
    from pydantic import ValidationError

    from neurova.api.endpoints.scheduler import TaskCreate, TaskUpdate

    created = TaskCreate(name="n", action="send_message", max_runs=2)
    assert created.max_runs == 2
    assert TaskUpdate(max_runs=3).max_runs == 3
    with pytest.raises(ValidationError):
        TaskCreate(name="n", action="send_message", max_runs=0)


def testHandlerTimeoutMarksFailed(scheduler):
    scheduler._taskTimeoutSeconds = 0.2
    release = threading.Event()
    scheduler.register_handler("hang", lambda task, ctx: release.wait(2.0))
    task = scheduler.schedule_task(name="hang", action="hang")
    task.scheduled_at = time.time() - 1
    started = time.monotonic()
    try:
        scheduler._execute_task(task)
    finally:
        release.set()
    elapsed = time.monotonic() - started
    assert task.status == "failed", "超时任务必须诚实失败"
    assert task.last_error and "timed out" in task.last_error.lower()
    assert elapsed < 1.5, f"超时未生效，阻塞了 {elapsed:.2f}s"
