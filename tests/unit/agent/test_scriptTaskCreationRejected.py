# -*- coding: utf-8 -*-
"""M-09：SCRIPT 定时任务创建显式拒绝守卫。

根因：`ScriptTaskExecutor` 的受限 exec 在 CPython 下仍可通过类对象内省逃逸
（`().__class__.__bases__[0].__subclasses__()` 等）拿到模块 globals；当前
唯一 AutomationTask 构造点是 WORKFLOW（projects_api），无外部入口，属潜伏面。
一旦后续新增用户可建 SCRIPT 任务入口即等价认证用户 RCE，故在构造处显式拒绝
所有 SCRIPT 任务（含 request.type=SCRIPT 的错配形态），并留注释与回归守卫。
"""

from __future__ import annotations

import pytest

from neurova.agent.scheduler import (
    AutomationTask,
    TaskRequest,
    TaskType,
)


class TestScriptTaskCreationRejected:
    def testScriptTaskRejected(self):
        with pytest.raises(ValueError, match="SCRIPT"):
            AutomationTask(
                id="script-1",
                name="逃逸脚本",
                type=TaskType.SCRIPT,
                request=TaskRequest(type=TaskType.SCRIPT, script="result = 1"),
            )

    def testScriptRequestRejectedEvenWhenTaskTypeMisses(self):
        with pytest.raises(ValueError, match="SCRIPT"):
            AutomationTask(
                id="script-2",
                name="错配脚本",
                type=TaskType.AGENT,
                request=TaskRequest(type=TaskType.SCRIPT, script="result = 1"),
            )

    def testFromDictScriptTaskRejected(self):
        raw = {
            "id": "script-3",
            "name": "台账脚本",
            "type": "script",
            "request": {"type": "script", "script": "result = 1"},
        }
        with pytest.raises(ValueError, match="SCRIPT"):
            AutomationTask.from_dict(raw)

    def testNonScriptTasksStillConstruct(self):
        task = AutomationTask(
            id="workflow-1",
            name="正常定时工作流",
            type=TaskType.WORKFLOW,
            request=TaskRequest(type=TaskType.WORKFLOW, workflow_id="wf-1"),
        )
        assert task.type is TaskType.WORKFLOW
        assert task.request is not None and task.request.workflow_id == "wf-1"
