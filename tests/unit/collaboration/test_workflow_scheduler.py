# -*- coding: utf-8 -*-
"""统一调度器（TaskScheduler）的 cron/interval/一次性/持久化契约。"""

import math
from datetime import datetime

import pytest

from neurova.agent.scheduler import (
    AutomationTask,
    TaskRequest,
    TaskScheduler,
    TaskType,
    computeNextRun,
)


@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    import neurova.agent.scheduler as sched_mod

    monkeypatch.setenv("NEUROVA_SCHEDULER_LEDGER", str(tmp_path / "sched.json"))
    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    yield TaskScheduler()
    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)


class _OkExecutor:
    async def validate(self, task):
        return True, None

    async def execute(self, task, Execution):
        return {"success": True, "result": {"ok": True}}


def test_interval_sets_next_run_on_schedule(scheduler):
    task = scheduler.schedule_task(
        name="interval-task", action="send_message", interval_seconds=300,
        parameters={"message": "hi"},
    )
    assert task.next_run_at is not None
    assert math.isclose(task.next_run_at.timestamp() - datetime.now().timestamp(), 300, abs_tol=5)


def test_cron_sets_next_run_on_schedule(scheduler):
    task = scheduler.schedule_task(
        name="cron-task", action="send_message", cron_expression="0 9 * * 0,2,4",
        parameters={"message": "hi"},
    )
    assert task.next_run_at is not None
    from zoneinfo import ZoneInfo

    base = datetime(2026, 8, 31, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
    nxt = computeNextRun(cron_expression="0 9 * * 0,2,4", after=base)
    assert nxt is not None
    # 2026-09-02 09:00 +08（周三；APScheduler day_of_week 0=周一）
    assert abs(nxt - datetime(2026, 9, 2, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()) < 5


@pytest.mark.asyncio
async def test_cron_reschedules_after_completion(scheduler):
    scheduler._executors[TaskType.AGENT] = _OkExecutor()
    task = scheduler.schedule_task(
        name="cron-task", action="send_message", cron_expression="0 9 * * *",
        parameters={"message": "hi"},
    )
    await scheduler.execute_task(task.task_id)
    task = scheduler.get_task(task.task_id)
    assert task.status == "pending"
    assert task.next_run_at is not None and task.next_run_at.timestamp() > datetime.now().timestamp()


@pytest.mark.asyncio
async def test_interval_reschedules_after_completion(scheduler):
    scheduler._executors[TaskType.AGENT] = _OkExecutor()
    task = scheduler.schedule_task(
        name="int-task", action="send_message", interval_seconds=60,
        parameters={"message": "hi"},
    )
    await scheduler.execute_task(task.task_id)
    task = scheduler.get_task(task.task_id)
    assert task.status == "pending"
    assert task.next_run_at is not None


@pytest.mark.asyncio
async def test_one_shot_stays_completed(scheduler):
    scheduler._executors[TaskType.AGENT] = _OkExecutor()
    task = scheduler.schedule_task(
        name="once", action="send_message",
        scheduled_at=datetime.now().timestamp() + 1, parameters={"message": "hi"},
    )
    await scheduler.execute_task(task.task_id)
    task = scheduler.get_task(task.task_id)
    assert task.status == "completed"


@pytest.mark.asyncio
async def test_handler_dispatch_and_unregistered_fails(scheduler):
    seen = {}

    class _CaptureExecutor:
        async def validate(self, task):
            return True, None

        async def execute(self, task, execution):
            seen["msg"] = task.parameters.get("message")
            return {"success": True}

    scheduler._executors[TaskType.AGENT] = _CaptureExecutor()
    task = scheduler.schedule_task(
        name="t", action="send_message", parameters={"message": "hello"},
    )
    await scheduler.execute_task(task.task_id)
    assert seen.get("msg") == "hello"
    assert scheduler.get_task(task.task_id).status == "completed"

    task2 = scheduler.schedule_task(name="t2", action="no_such_action")
    await scheduler.execute_task(task2.task_id)
    task2 = scheduler.get_task(task2.task_id)
    assert task2.status == "failed"
    assert task2.last_error


def test_persist_and_reload_after_restart(tmp_path, monkeypatch):
    """统一台账持久化：重启（新实例）后任务仍在且排程可续。"""
    import neurova.agent.scheduler as sched_mod

    store = tmp_path / "scheduler_tasks.json"
    monkeypatch.setenv("NEUROVA_SCHEDULER_LEDGER", str(store))
    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    s1 = TaskScheduler()
    task1 = s1.schedule_task(
        name="persist-me", action="send_message", cron_expression="0 9 * * *",
        parameters={"message": "hi"},
    )
    assert store.exists()

    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    s2 = TaskScheduler()
    try:
        task = s2.get_task(task1.task_id)
        assert task is not None
        assert task.name == "persist-me"
        assert task.cron_expression == "0 9 * * *"
        assert task.next_run_at is not None
    finally:
        TaskScheduler._instance = None
        monkeypatch.setattr(sched_mod, "_scheduler_instance", None)


@pytest.mark.asyncio
async def test_sendMessageResolvesDefaultAgent(scheduler, monkeypatch):
    from types import SimpleNamespace
    import neurova.api.app as app_module

    calls = []

    class _FakeAgent:
        async def chat(self, message, stream=False):
            calls.append((message, stream))
            return "reply"

    monkeypatch.setattr(
        app_module, "_app_state",
        SimpleNamespace(agents={"default": _FakeAgent()}, default_agent=None),
    )
    task = scheduler.schedule_task(
        name="msg", action="send_message", agent_id="", interval_seconds=60,
        parameters={"message": "hi"},
    )
    execution = await scheduler.execute_task(task.task_id)
    task = scheduler.get_task(task.task_id)
    assert execution is not None and execution.status.value == "success"
    assert calls == [("hi", False)]
    assert task.last_result["result"] == "reply"
    assert task.status == "pending"


@pytest.mark.asyncio
async def test_executeSkillDispatch(scheduler, monkeypatch):
    from types import SimpleNamespace
    import neurova.api.app as app_module

    seen = {}

    class _ToolExecutor:
        async def execute_skill_tool(self, skill_id, params):
            seen.update(skill_id=skill_id, params=params)
            return {"success": True, "output": "skill-ok"}

    agent = SimpleNamespace(tool_executor=_ToolExecutor())
    monkeypatch.setattr(
        app_module, "_app_state",
        SimpleNamespace(agents={"agent-x": agent}, default_agent=None),
    )
    task = scheduler.schedule_task(
        name="skill", action="execute_skill", agent_id="agent-x", interval_seconds=60,
        parameters={"skill_id": "demo", "k": "v"},
    )
    execution = await scheduler.execute_task(task.task_id)
    assert execution is not None and execution.status.value == "success"
    assert seen["skill_id"] == "demo" and seen["params"]["k"] == "v"


@pytest.mark.asyncio
async def test_runWorkflowDispatchUsesDefaultDeps(scheduler, monkeypatch):
    from types import SimpleNamespace
    import neurova.api.endpoints.neurflow_api as nf

    class _Instance:
        id = "exec-1"
        status = SimpleNamespace(value="completed")
        outputs = {"answer": 42}
        error = None

    async def _run(workflow, inputs):
        assert workflow == "wf-obj" and inputs == {"q": "x"}
        return _Instance()

    monkeypatch.setattr(
        nf, "get_workflow_agent_deps",
        lambda: {
            "load_published_workflow": lambda ref: "wf-obj" if ref == "wf1" else None,
            "run_workflow": _run,
        },
    )
    task = scheduler.schedule_task(
        name="wf", action="run_workflow", interval_seconds=60,
        parameters={"workflow_id": "wf1", "inputs": {"q": "x"}},
    )
    execution = await scheduler.execute_task(task.task_id)
    task = scheduler.get_task(task.task_id)
    assert execution is not None and execution.status.value == "success"
    assert task.last_result["success"] is True
    assert task.last_result["outputs"] == {"answer": 42}
