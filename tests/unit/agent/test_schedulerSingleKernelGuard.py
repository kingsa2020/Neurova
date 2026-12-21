# -*- coding: utf-8 -*-
"""§4.1 双调度器收口守卫（R7/R8）：单一调度内核、单一台账路径、消费方全迁。

根因：`agent/scheduler.py::TaskScheduler`（APScheduler）与
`collaborate/workflow/scheduler.py::AgentScheduler`（JSON+1s 线程轮询）并存，
存储/单例/启动/关停/消费方各管一半。本档在统一前为红灯，转绿后常驻。
"""

from __future__ import annotations

import ast
import json
import pathlib
import re

import pytest

from tests.ast_scan import importersOfModule, sourceCode

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCHEDULER_FILE = REPO_ROOT / "neurova" / "agent" / "scheduler.py"
OLD_SCHEDULER_FILE = REPO_ROOT / "neurova" / "collaborate" / "workflow" / "scheduler.py"
OLD_MODELS_FILE = REPO_ROOT / "neurova" / "collaborate" / "workflow" / "models.py"


def _productionPythonFiles():
    return [
        p for p in (REPO_ROOT / "neurova").rglob("*.py")
        if "__pycache__" not in p.parts
    ]


def testLegacySchedulerModulesAreRetired():
    assert not OLD_SCHEDULER_FILE.exists(), "旧双轨调度器实现仍在生产树：%s" % OLD_SCHEDULER_FILE
    assert not OLD_MODELS_FILE.exists(), "旧调度数据模型仍在生产树：%s" % OLD_MODELS_FILE
    offenders = importersOfModule(REPO_ROOT / "neurova", "neurova.collaborate.workflow.scheduler")
    assert not offenders, "生产侧仍有旧调度器引用：%s" % (offenders,)


def testOnlyOneSchedulerKernelAndOneLedgerPath():
    source = sourceCode(SCHEDULER_FILE)
    assert "class TaskScheduler" in source
    assert "NEUROVA_SCHEDULER_LEDGER" in source
    assert "def _ledger_path" in source

    offenders = []
    for path in _productionPythonFiles():
        text = path.read_text(encoding="utf-8", errors="ignore")
        rel = path.relative_to(REPO_ROOT).as_posix()
        if re.search(r"\bclass\s+AgentScheduler\b", text):
            offenders.append(f"{rel}:仍定义 AgentScheduler")
        if "NEUROVA_SCHEDULER_STORE" in text:
            offenders.append(f"{rel}:仍读旧环境变量 NEUROVA_SCHEDULER_STORE")
        # 旧文件名只允许在唯一调度内核的迁移读取里出现，别处不得再拼路径
        if "scheduler_tasks.json" in text and rel != "neurova/agent/scheduler.py":
            offenders.append(f"{rel}:仍引用旧台账文件名 scheduler_tasks.json")
    assert not offenders, "调度器双轨残留：\n  " + "\n  ".join(offenders)


def testAllConsumersImportUnifiedScheduler():
    consumers = {
        "neurova/api/endpoints/scheduler.py": "neurova.agent.scheduler",
        "neurova/agent_migration.py": "neurova.agent.scheduler",
        "neurova/api/endpoints/agent_package.py": "neurova.agent.scheduler",
        "neurova/tool_layers/workflow_tools.py": "neurova.agent.scheduler",
        "neurova/api/app_lifecycle.py": "neurova.agent.scheduler",
    }
    missing = []
    for rel, module in consumers.items():
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "neurova.collaborate.workflow" not in text, f"{rel} 仍引用旧调度器模块"
        if module not in text:
            missing.append(f"{rel} 未改用 {module}")
    assert not missing, "；".join(missing)


def testLifecycleShutdownStopsUnifiedScheduler():
    tree = ast.parse((REPO_ROOT / "neurova/api/app_lifecycle.py").read_text(encoding="utf-8"))
    shutdown = next(
        (n for n in ast.walk(tree)
         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "_on_shutdown"),
        None,
    )
    assert shutdown is not None
    body = ast.get_source_segment(
        (REPO_ROOT / "neurova/api/app_lifecycle.py").read_text(encoding="utf-8"), shutdown
    ) or ""
    assert "neurova.agent.scheduler" in body, "shutdown 未停统一调度器"
    assert "get_scheduler().stop" in body, "shutdown 未调用 TaskScheduler.stop()"


@pytest.mark.asyncio
async def testUnifiedAgentCronApiOnTaskScheduler(tmp_path, monkeypatch):
    import neurova.agent.scheduler as sched_mod

    monkeypatch.setenv("NEUROVA_SCHEDULER_LEDGER", str(tmp_path / "task-ledger.json"))
    monkeypatch.setattr(sched_mod.TaskScheduler, "start", lambda self: None)
    sched_mod.TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    scheduler = sched_mod.TaskScheduler()
    try:
        task = scheduler.schedule_task(
            name="agent-cron", action="send_message", agent_id="agent-x",
            interval_seconds=3600, parameters={"message": "hi"},
            owner_user_id="u1", max_runs=2,
        )
        assert task.task_id
        assert task.agent_id == "agent-x"
        assert task.action == "send_message"
        assert task.parameters["message"] == "hi"
        assert task.status == "pending"
        assert task.next_run_at is not None
        assert scheduler.get_task(task.task_id) is task

        stats = scheduler.get_statistics()
        assert stats["total_tasks"] == 1 and stats["is_running"] is False

        paused = scheduler.pause_task(task.task_id)
        assert paused is not None and paused.status == "paused"
        assert scheduler.pause_task(task.task_id) is None
        resumed = scheduler.resume_task(task.task_id)
        assert resumed is not None and resumed.status == "pending"

        updated = scheduler.update_task(task.task_id, {"cron_expression": "*/5 * * * *"})
        assert updated is not None
        assert updated.cron_expression == "*/5 * * * *"
        assert updated.interval_seconds is None
        with pytest.raises(ValueError):
            scheduler.update_task(task.task_id, {"cron_expression": "not-a-cron"})

        cancelled = scheduler.cancel_task(task.task_id)
        assert cancelled is not None and cancelled.status == "cancelled"
        assert scheduler.remove_task(task.task_id) is True
        assert scheduler.get_task(task.task_id) is None
    finally:
        sched_mod.TaskScheduler._instance = None
        sched_mod._scheduler_instance = None


def testLegacySchedulerLedgerMigratesIntoCanonicalStore(tmp_path, monkeypatch):
    import neurova.agent.scheduler as sched_mod

    data_root = tmp_path / "data"
    data_root.mkdir()
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(data_root))
    monkeypatch.delenv("NEUROVA_SCHEDULER_LEDGER", raising=False)
    monkeypatch.delenv("NEUROVA_SCHEDULER_STORE", raising=False)
    legacy = data_root / "scheduler_tasks.json"
    legacy.write_text(json.dumps([{
        "task_id": "legacy-1", "name": "旧任务", "description": "d",
        "scheduled_at": None, "interval_seconds": 60, "cron_expression": None,
        "agent_id": "agent-x", "owner_user_id": "u1", "action": "send_message",
        "parameters": {"message": "hi"}, "status": "pending",
        "created_at": 1700000000.0, "updated_at": 1700000001.0,
        "last_run_at": None, "next_run_at": 1700000060.0, "run_count": 0,
        "max_runs": 1, "last_result": None, "last_error": None,
    }], ensure_ascii=False), encoding="utf-8")

    sched_mod.TaskScheduler._instance = None
    monkeypatch.setattr(sched_mod, "_scheduler_instance", None)
    try:
        scheduler = sched_mod.TaskScheduler()
        migrated = scheduler.get_task("legacy-1")
        assert migrated is not None, "旧台账任务未迁入统一调度器（升级即丢任务）"
        assert migrated.name == "旧任务"
        assert migrated.agent_id == "agent-x"
        assert migrated.interval_seconds == 60
        assert migrated.max_runs == 1
        canonical = data_root / "agent_scheduler_tasks.json"
        assert canonical.exists(), "迁移后未落统一台账"
        payload = json.loads(canonical.read_text(encoding="utf-8"))
        assert "legacy-1" in payload["tasks"]
        assert not legacy.exists(), "旧台账文件迁移后未收口（双文件仍并存）"
    finally:
        sched_mod.TaskScheduler._instance = None
        sched_mod._scheduler_instance = None
