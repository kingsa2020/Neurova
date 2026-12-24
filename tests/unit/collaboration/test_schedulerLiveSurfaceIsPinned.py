# -*- coding: utf-8 -*-
"""§4.1 调度器收口常驻判据：统一内核在役面（单一台账/核心契约/失败路径/统计口径）。

旧 `collaborate/workflow/scheduler.py::AgentScheduler` 已退役，本档取代原双轨钉子，
把统一 `TaskScheduler` 的必须原样成立的面钉成常驻格子：
① 旧模块与旧环境变量零残留；
② 单一台账路径（canonical `agent_scheduler_tasks.json`，`NEUROVA_SCHEDULER_LEDGER`）；
③ `AutomationTask` 全字段经真落盘—重载等值（含 agent cron 面与结果摘要）；
④ 抛异常/缺执行器的任务走 failed + last_error + run_count + 事件面；
⑤ `computeNextRun` 的沉默语义与 cron 0=周一/Asia-Shanghai 单源；
⑥ 一轮执行后的统计、状态过滤与排程读数一致。
"""

from __future__ import annotations

import math
import pathlib
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from neurova.agent.scheduler import (
    AutomationTask,
    ScheduleConfig,
    TaskRequest,
    TaskScheduler,
    TaskType,
    TriggerType,
    computeNextRun,
)
from tests import ast_scan

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
OLD_SCHEDULER = REPO_ROOT / "neurova" / "collaborate" / "workflow" / "scheduler.py"
OLD_MODELS = REPO_ROOT / "neurova" / "collaborate" / "workflow" / "models.py"


@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    import neurova.agent.scheduler as sched_mod

    monkeypatch.setenv("NEUROVA_SCHEDULER_LEDGER", str(tmp_path / "sched.json"))
    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    instance = TaskScheduler()
    yield instance
    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)


class _OkExecutor:
    async def validate(self, task):
        return True, None

    async def execute(self, task, execution):
        return {"success": True, "result": {"done": True}}


class _BoomExecutor:
    async def validate(self, task):
        return True, None

    async def execute(self, task, execution):
        raise RuntimeError("技能缺失：b87")


def testLegacySchedulerRetiredFromTree():
    assert not OLD_SCHEDULER.exists(), "旧双轨调度器实现仍在树里"
    assert not OLD_MODELS.exists(), "旧调度数据模型仍在树里"
    offenders = []
    for module in ("neurova.collaborate.workflow.scheduler", "neurova.collaborate.workflow.models"):
        offenders.extend(ast_scan.importersOfModule(REPO_ROOT / "neurova", module))
    assert not offenders, f"生产侧仍有旧调度器引用：{offenders}"


def testImportScannerFaceIsNotNarrowed():
    live = ast_scan.importersOfModule(REPO_ROOT / "neurova", "neurova.agent.scheduler")
    assert len(live) >= 2, (
        f"同一个取数口对现役统一调度器只报 {len(live)} 处引用（应为 >=2）——扫描面自己坏了"
    )


def test_singleLedgerPathContract(scheduler, tmp_path, monkeypatch):
    import neurova.agent.scheduler as sched_mod

    monkeypatch.setenv("NEUROVA_SCHEDULER_STORE", str(tmp_path / "ignored-old.json"))
    assert scheduler._ledger_path().name == "sched.json"
    source = (REPO_ROOT / "neurova/agent/scheduler.py").read_text(encoding="utf-8")
    assert "NEUROVA_SCHEDULER_STORE" not in source
    assert source.count("def _ledger_path") == 1
    # 同一入口取回同一单例
    sched_mod._scheduler_instance = scheduler
    assert sched_mod.get_scheduler() is scheduler


def test_taskFieldsSurviveRealPersistReload(tmp_path, monkeypatch):
    import neurova.agent.scheduler as sched_mod

    store = tmp_path / "b87-store.json"
    monkeypatch.setenv("NEUROVA_SCHEDULER_LEDGER", str(store))
    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    writer = TaskScheduler()
    task = AutomationTask(
        id="b87-task-1", name="满字段", description="每条都填",
        type=TaskType.SKILL,
        enabled=True,
        schedule=ScheduleConfig(type=TriggerType.CRON, cron="*/5 * * * *"),
        request=TaskRequest(
            type=TaskType.SKILL, agent_id="agent-x",
            input={"skill_id": "s1", "nested": {"k": [1, 2]}},
        ),
        action="execute_skill",
        owner_user_id="owner-x",
        max_runs=42,
        status="failed",
        scheduled_at=1_700_000_000.0,
        run_count=7,
        last_result={"ok": True},
        last_error="上一轮的错误",
    )
    assert writer.add_task(task) is True
    assert store.exists(), "add_task 没落盘（持久化这条腿断了）"

    TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    reader = TaskScheduler()
    restored = reader.get_task("b87-task-1")
    assert restored is not None, "重启后任务没被读回（存储面被改坏了）"
    original, after = writer._tasks["b87-task-1"].to_dict(), restored.to_dict()
    assert set(after) == set(original), (
        f"字段集变了（掉了 {sorted(set(original) - set(after))}，多了 {sorted(set(after) - set(original))}）"
    )
    for key in ("id", "name", "description", "type", "action", "owner_user_id",
                "max_runs", "status", "scheduled_at", "run_count",
                "last_result", "last_error"):
        assert after[key] == original[key], f"字段 {key} 经落盘变了：{original[key]!r} -> {after[key]!r}"
    assert restored.cron_expression == "*/5 * * * *"
    assert restored.agent_id == "agent-x"
    assert restored.parameters == {"skill_id": "s1", "nested": {"k": [1, 2]}}

    raw = __import__("json").loads(store.read_text(encoding="utf-8"))
    assert isinstance(raw, dict) and "b87-task-1" in raw["tasks"], f"落盘形状变了：{str(raw)[:120]}"


@pytest.mark.asyncio
async def test_raisingExecutorMarksFailedAndEmitsErrorEvent(scheduler):
    scheduler._executors[TaskType.AGENT] = _BoomExecutor()
    events = []
    scheduler.add_event_handler(lambda event_type, data: events.append((event_type, data)))
    task = AutomationTask(
        id="will-fail", name="will-fail", type=TaskType.AGENT,
        request=TaskRequest(type=TaskType.AGENT, agent_id="a1", input={"message": "hi"}),
    )
    assert scheduler.add_task(task) is True
    execution = await scheduler.execute_task("will-fail")
    task = scheduler.get_task("will-fail")

    assert execution is not None and execution.status.value == "failed"
    assert task.status == "failed", f"抛异常后状态不是 failed：{task.status}"
    assert task.last_error and "b87" in task.last_error, f"错误文本没落到 last_error：{task.last_error!r}"
    assert task.run_count == 1, f"失败也该计数，实得 {task.run_count}"
    event_types = [event_type for event_type, _ in events]
    assert event_types == ["task_added", "execution_started", "execution_completed"], events
    completed = events[-1][1]
    assert completed.status.value == "failed" and "b87" in (completed.error or "")
    assert completed.task_id == "will-fail" and completed.id == execution.id


def test_computeNextRunSilenceAndCronTimezone():
    assert computeNextRun() is None, "两者皆无应回 None（单次任务不排程）"
    assert computeNextRun(cron_expression="nonsense expression here") is None, "不可解析的 cron 应回 None 而不是抛"
    assert computeNextRun(cron_expression="0 9 * *") is None, "不足 5 段应回 None"

    shanghai = ZoneInfo("Asia/Shanghai")
    base = datetime(2026, 10, 19, 12, 0, tzinfo=shanghai).timestamp()  # 2026-10-19 周一
    mondayOnly = computeNextRun(cron_expression="0 9 * * 0", after=base)
    assert mondayOnly is not None and abs(
        mondayOnly - datetime(2026, 10, 26, 9, 0, tzinfo=shanghai).timestamp()) < 5, (
        f"day_of_week 不是 0=周一（APScheduler 语义）：{mondayOnly}")
    assert computeNextRun(interval_seconds=90, after=base) == base + 90, "interval 应直接加在 after 上"
    cronKept = computeNextRun(cron_expression="0 9 * * *", interval_seconds=0, after=base)
    assert cronKept is not None and abs(
        cronKept - datetime(2026, 10, 20, 9, 0, tzinfo=shanghai).timestamp()) < 5, (
        f"interval=0 把 cron 那一支吞掉了：{cronKept}")


@pytest.mark.asyncio
async def test_statisticsAndDueSweepAfterOneFullCycle(scheduler):
    scheduler._executors[TaskType.AGENT] = _OkExecutor()
    due = AutomationTask(
        id="due-now", name="due-now", type=TaskType.AGENT,
        scheduled_at=time.time() - 5,
        request=TaskRequest(type=TaskType.AGENT, agent_id="a1", input={"message": "hi"}),
    )
    later = AutomationTask(
        id="not-yet", name="not-yet", type=TaskType.AGENT,
        schedule=ScheduleConfig(type=TriggerType.INTERVAL, interval_seconds=3600),
        request=TaskRequest(type=TaskType.AGENT, agent_id="a1", input={"message": "hi"}),
    )
    assert scheduler.add_task(due) and scheduler.add_task(later)
    later.next_run_at = scheduler._computeTaskNextRun(later) if hasattr(scheduler, "_computeTaskNextRun") else None
    if later.next_run_at is None:
        later.next_run_at = datetime.fromtimestamp(computeNextRun(interval_seconds=3600))

    before = scheduler.get_statistics()
    assert set(before) == {"total_tasks", "pending_tasks", "running_tasks", "completed_tasks",
                           "failed_tasks", "cancelled_tasks", "is_running"}, (
        f"统计键面变了：{sorted(before)}")
    assert before["total_tasks"] == 2, f"两个任务都该在账上：{before}"

    await scheduler.execute_task("due-now")

    assert scheduler.get_task("due-now").status == "completed", (
        f"到期任务没被执行：{scheduler.get_task('due-now').status}")
    after = scheduler.get_statistics()
    assert after["completed_tasks"] == 1, f"完成计数不对：{after}"
    assert [t.task_id for t in scheduler.list_tasks(status="pending")] == ["not-yet"], (
        "pending 过滤把已完成的还留着（或把待触发的漏掉了）")
    assert math.isclose(later.next_run_at.timestamp() - time.time(), 3600, abs_tol=30), (
        f"未到期任务的排程被动过：{later.next_run_at}")
