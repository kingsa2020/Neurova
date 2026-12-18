# -*- coding: utf-8 -*-
"""F-44：scripted workflow 私有属性拦截 + resume 脚本哈希/调用匹配校验。"""
from __future__ import annotations

import asyncio

import pytest

from neurova.workflow.scripted import WorkflowJournal, runScriptedWorkflowSubprocess, validateScript


def testValidatorRejectsPrivateAttrAndNames():
    badAttr = "async def main(ctx):\n    ctx._send({'type': 'done', 'success': True})\n"
    assert validateScript(badAttr), "单下划线属性未拦截"
    badName = "async def main(ctx):\n    _helper = 1\n"
    assert validateScript(badName), "单下划线标识符未拦截"
    good = "async def main(ctx):\n    r = await ctx.callTool('t', {})\n    ctx.log('ok')\n"
    assert validateScript(good) == []


def testResumeRejectsChangedScriptHash(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    journal = WorkflowJournal("f44-hash")
    live = []

    async def callTool(name, params):
        live.append(name)
        return {"success": True, "name": name}

    scriptA = "async def main(ctx):\n    await ctx.callTool('t1', {'a': 1})\n"
    scriptB = "async def main(ctx):\n    await ctx.callTool('t2', {'a': 2})\n"
    first = asyncio.run(runScriptedWorkflowSubprocess(scriptA, callTool, journal))
    assert first["success"] is True
    rows = journal.readRows()
    assert rows and all(r.get("scriptHash") for r in rows), "journal 行必须带 scriptHash"

    invokedBefore = len(live)
    second = asyncio.run(
        runScriptedWorkflowSubprocess(scriptB, callTool, journal, resumeRows=rows)
    )
    assert second["success"] is False
    assert second.get("status") == "replay_mismatch"
    assert len(live) == invokedBefore, "脚本已变更不得复用旧结果或执行副作用"


def testResumeRejectsMismatchedCallToolRow(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    journal = WorkflowJournal("f44-call")
    live = []

    async def callTool(name, params):
        live.append(name)
        return {"success": True, "name": name}

    script = "async def main(ctx):\n    await ctx.callTool('t1', {'a': 1})\n"
    assert asyncio.run(runScriptedWorkflowSubprocess(script, callTool, journal))["success"] is True
    rows = journal.readRows()
    for row in rows:
        if row.get("kind") == "callTool":
            row["name"] = "t_other"
            row["params"] = {"a": 999}
    invokedBefore = len(live)
    result = asyncio.run(
        runScriptedWorkflowSubprocess(script, callTool, journal, resumeRows=rows)
    )
    assert result["success"] is False
    assert result.get("status") == "replay_mismatch"
    assert len(live) == invokedBefore, "journal 调用与脚本调用不匹配时不得执行新副作用"
