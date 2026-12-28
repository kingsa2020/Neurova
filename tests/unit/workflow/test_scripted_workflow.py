# -*- coding: utf-8 -*-
"""P3-14：受限脚本化工作流——静态校验/受限执行/journal 续跑/执行器接线。
"""

import asyncio
import hashlib
import json
import uuid
from unittest.mock import MagicMock

import pytest

from neurova.workflow.scripted import (
    WorkflowJournal,
    runScriptedWorkflowSubprocess,
    validateScript,
)
from neurova.tool_layers.workflow_tools import WorkflowToolsMixin


@pytest.fixture(autouse=True)
def isolateWorkflowJournalRoot(monkeypatch, tmp_path):
    """每个用例独享数据根：固定 runId 的 journal 不跨用例/跨轮次累积。"""
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))


VALID = """
async def main(ctx):
    ctx.log("开始")
    r1 = await ctx.callTool("file_read", {"file_path": "/tmp/a.txt"})
    ctx.setVar("结果", r1)
    await ctx.sleep(0)
"""


class TestValidator:
    def test_valid_script_passes(self):
        assert validateScript(VALID) == []

    def test_import_rejected(self):
        v = validateScript("import os\nasync def main(ctx):\n    ctx.log('x')")
        assert any("import" in v for v in v)

    def test_from_import_rejected(self):
        v = validateScript("from os import path\nasync def main(ctx):\n    pass")
        assert any("import" in v for v in v)

    def test_eval_rejected(self):
        v = validateScript("async def main(ctx):\n    eval('1+1')")
        assert any("eval" in v for v in v)

    def test_open_rejected(self):
        v = validateScript("async def main(ctx):\n    open('/etc/passwd')")
        assert any("open" in v for v in v)

    def test_dunder_rejected(self):
        v = validateScript("async def main(ctx):\n    ctx.__class__")
        assert any("dunder" in v for v in v)

    def test_missing_main_rejected(self):
        assert validateScript("x = 1") != []

    def test_sync_main_rejected(self):
        v = validateScript("def main(ctx):\n    pass")
        assert any("async def main" in v for v in v)

    def test_global_rejected(self):
        v = validateScript("async def main(ctx):\n    global x")
        assert any("global" in v for v in v)


class TestEngine:
    def test_happy_path_journals_calls(self, tmp_path):
        journal = WorkflowJournal("happy")
        calls = []

        async def callTool(name, params):
            calls.append((name, params))
            return {"success": True, "content": f"{name}-结果"}

        script = (
            "async def main(ctx):\n"
            "    ctx.log('开始')\n"
            "    a = await ctx.callTool('file_read', {'p': 1})\n"
            "    b = await ctx.callTool('web_search', {'q': 2})\n"
            "    ctx.setVar('两个', [a, b])\n"
        )
        result = asyncio.run(runScriptedWorkflowSubprocess(script, callTool, journal))
        assert result["success"] is True
        assert result["vars"]["两个"][0]["content"] == "file_read-结果"
        assert result["logs"] == ["开始"]
        assert len(calls) == 2
        kinds = [r["kind"] for r in journal.readRows()]
        assert kinds.count("callTool") == 2

    def test_resume_reuses_journaled_results(self, tmp_path):
        journal = WorkflowJournal("resume-me")
        liveCalls = []

        async def callTool(name, params):
            liveCalls.append((name, params))
            return {"success": True, "n": len(liveCalls)}

        script = (
            "async def main(ctx):\n"
            "    a = await ctx.callTool('t1', {})\n"
            "    b = await ctx.callTool('t2', {})\n"
            "    c = await ctx.callTool('t3', {})\n"
            "    ctx.setVar('count', c['n'])\n"
        )
        asyncio.run(runScriptedWorkflowSubprocess(script, callTool, journal))
        assert len(liveCalls) == 3

        # 续跑：journal 里已有 3 次调用——复用结果，不重复执行副作用
        result = asyncio.run(
            runScriptedWorkflowSubprocess(script, callTool, journal, resumeRows=journal.readRows())
        )
        assert result["success"] is True
        assert result["replayed_calls"] == 3
        assert len(liveCalls) == 3, "续跑不得重复执行已留痕的调用"
        assert result["vars"]["count"] == 3

    def test_timeout_is_honest(self, tmp_path):
        journal = WorkflowJournal("timeout")
        script = (
            "async def main(ctx):\n"
            "    await ctx.sleep(30)\n"
        )
        result = asyncio.run(
            runScriptedWorkflowSubprocess(script, lambda n, p: None, journal, timeout=5)
        )
        assert result["success"] is False
        assert "超时" in result["error"]

    def test_script_exception_is_honest(self, tmp_path):
        journal = WorkflowJournal("boom")
        script = (
            "async def main(ctx):\n"
            "    ctx.log('before')\n"
            "    raise RuntimeError('炸了')\n"
        )
        result = asyncio.run(runScriptedWorkflowSubprocess(script, lambda n, p: None, journal))
        assert result["success"] is False
        assert "炸了" in result["error"]
        assert result["logs"] == ["before"]

    def test_invalid_script_rejected_before_exec(self, tmp_path):
        result = asyncio.run(
            runScriptedWorkflowSubprocess("import os", lambda n, p: None, WorkflowJournal("bad"))
        )
        assert result["success"] is False
        assert result["errors"]

    def testReplayRejectsUnconsumedHistoryRows(self):
        runId = f"w02-extra-{uuid.uuid4().hex}"
        journal = WorkflowJournal(runId)
        script = (
            "async def main(ctx):\n"
            "    await ctx.callTool('t1', {})\n"
        )

        async def callTool(name, params):
            return {"success": True, "name": name}

        asyncio.run(runScriptedWorkflowSubprocess(script, callTool, journal))
        rows = journal.readRows()
        callRow = next(row for row in rows if row.get("kind") == "callTool")
        extraRow = dict(callRow)
        extraRow.update({"seq": 2, "name": "t2", "params": {"extra": True}})

        result = asyncio.run(
            runScriptedWorkflowSubprocess(
                script, callTool, journal, resumeRows=rows + [extraRow]
            )
        )

        assert result["success"] is False
        assert result["status"] == "replay_mismatch"
        assert "未消费" in result["error"]
        assert result["replayed_calls"] == 1

    def testReplayWithFewerHistoryRowsConsumesOnlyMatchedPrefix(self):
        runId = f"w02-fewer-{uuid.uuid4().hex}"
        journal = WorkflowJournal(runId)
        script = (
            "async def main(ctx):\n"
            "    await ctx.callTool('t1', {})\n"
            "    await ctx.callTool('t2', {})\n"
        )
        liveCalls = []

        async def callTool(name, params):
            liveCalls.append(name)
            return {"success": True, "name": name, "live": True}

        asyncio.run(runScriptedWorkflowSubprocess(script, callTool, journal))
        firstCall = next(
            row for row in journal.readRows() if row.get("kind") == "callTool"
        )
        liveCalls.clear()

        # 历史只留 1 条：只重放 1 次，第 2 次调用真实执行，指标按实际消费数计。
        result = asyncio.run(
            runScriptedWorkflowSubprocess(
                script, callTool, journal, resumeRows=[firstCall]
            )
        )
        assert result["success"] is True
        assert result["replayed_calls"] == 1
        assert liveCalls == ["t2"]

    def testReplayWithZeroHistoryRowsStartsFresh(self):
        runId = f"w02-zero-{uuid.uuid4().hex}"
        journal = WorkflowJournal(runId)
        script = "async def main(ctx):\n    await ctx.callTool('t1', {})\n"
        liveCalls = []

        async def callTool(name, params):
            liveCalls.append(name)
            return {"success": True}

        result = asyncio.run(
            runScriptedWorkflowSubprocess(script, callTool, journal, resumeRows=[])
        )
        assert result["success"] is True
        assert result["replayed_calls"] == 0
        assert liveCalls == ["t1"]


class TestW06StartFrameAndJournal:
    def testStartFrameDropsReplayCalls(self, monkeypatch):
        import neurova.workflow.scripted.engine as engineMod

        written = []
        lines = [
            (json.dumps({"type": "callTool", "seq": 1, "name": "t1", "params": {}}) + "\n").encode(),
            (json.dumps({"type": "done", "success": True, "logs": [], "vars": {}}) + "\n").encode(),
        ]

        class FakeStdin:
            def write(self, data):
                written.append(data)

            async def drain(self):
                return None

        class FakeStdout:
            def __init__(self):
                self._lines = list(lines)

            async def readline(self):
                return self._lines.pop(0) if self._lines else b""

        class FakeProc:
            def __init__(self):
                self.stdin = FakeStdin()
                self.stdout = FakeStdout()
                self.stderr = None
                self.returncode = None

            async def wait(self):
                self.returncode = 0
                return 0

            def kill(self):
                self.returncode = -9

        async def fakeCreate(*args, **kwargs):
            return FakeProc()

        monkeypatch.setattr(engineMod.asyncio, "create_subprocess_exec", fakeCreate)
        script = "async def main(ctx):\n    await ctx.callTool('t1', {})\n"
        resumeRows = [{
            "seq": 1, "kind": "callTool", "name": "t1", "params": {},
            "result": {"ok": True},
            "scriptHash": hashlib.sha256(script.encode("utf-8")).hexdigest(),
        }]
        result = asyncio.run(engineMod.runScriptedWorkflowSubprocess(
            script, lambda n, p: None, resumeRows=resumeRows))
        assert result["success"] is True
        assert result["replayed_calls"] == 1
        startFrame = json.loads(written[0].decode("utf-8").splitlines()[0])
        assert "replayCalls" not in startFrame, "子进程不消费 replayCalls，启动帧不得重复传输历史"
        assert set(startFrame) == {"type", "script", "safeBuiltins"}

    def testJournalAppendStreamsWithoutWholeFileRewrite(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
        journal = WorkflowJournal("w06-stream")
        journal.path.parent.mkdir(parents=True, exist_ok=True)
        seed = [{"seq": i, "kind": "log", "message": "x" * 200} for i in range(200)]
        journal.path.write_text(
            "".join(json.dumps(row) + "\n" for row in seed), encoding="utf-8")
        beforeSize = journal.path.stat().st_size
        pathClass = type(journal.path)

        originalReadText = pathClass.read_text

        def forbiddenReadText(self, *args, **kwargs):
            raise AssertionError("append 不应整份读回日志再原子重写")

        monkeypatch.setattr(pathClass, "read_text", forbiddenReadText)
        row = {"seq": 999, "kind": "log", "message": "tail"}
        journal.append(row)
        expectedLine = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
        assert journal.path.stat().st_size == beforeSize + len(expectedLine)
        monkeypatch.setattr(pathClass, "read_text", originalReadText)
        rows = journal.readRows()
        assert len(rows) == 201 and rows[-1] == row


class TestWorkflowToolRunIsolation:
    def testLongNameRetainsFullUniqueSuffix(self):
        async def run():
            return await WorkflowToolsMixin()._execute_scripted_workflow({
                "name": "a" * 60, "script": "async def main(ctx):\n    ctx.log('one')\n",
            })

        result = asyncio.run(run())
        assert result["success"]
        runId = result["run_id"]
        assert len(runId) <= 80
        assert uuid.UUID(hex=runId.rsplit("_", 1)[-1]).version == 4
        assert WorkflowJournal(runId).readRows()[0]["message"] == "one"

    def testConcurrentNewRunsHaveUniqueJournalIds(self):
        class ScriptedHarness(WorkflowToolsMixin):
            async def execute(self, toolName, toolParams):
                return {"success": True, "tool": toolName}

        harness = ScriptedHarness()
        scripts = [
            "async def main(ctx):\n    ctx.log('第一份脚本')\n",
            "async def main(ctx):\n    ctx.log('第二份脚本')\n",
        ]

        async def runConcurrently():
            return await asyncio.gather(
                harness._execute_scripted_workflow(
                    {"name": "demo", "script": scripts[0]}
                ),
                harness._execute_scripted_workflow(
                    {"name": "demo", "script": scripts[1]}
                ),
            )

        results = asyncio.run(runConcurrently())

        assert all(result["success"] is True for result in results)
        runIds = [result["run_id"] for result in results]
        assert len(set(runIds)) == 2
        for result, expectedLog in zip(results, ("第一份脚本", "第二份脚本")):
            rows = WorkflowJournal(result["run_id"]).readRows()
            assert [row["message"] for row in rows if row.get("kind") == "log"] == [
                expectedLog
            ]
        for script, runId in zip(scripts, runIds):
            resumed = asyncio.run(harness._execute_scripted_workflow(
                {"script": script, "resume_run_id": runId}
            ))
            assert resumed["success"] and resumed["run_id"] == runId
            assert resumed["replayed_calls"] == 0


class TestExecutorWiring:
    def _executor(self, monkeypatch, tmp_path):
        from neurova.tool_executor import ToolExecutor
        from neurova.security.approval_manager import ApprovalManager
        from neurova.security.governance import GovernancePolicy
        from neurova.security import governance as gov_mod

        approvals = ApprovalManager(tmp_path)
        monkeypatch.setattr("neurova.tool_executor._get_approval_manager", lambda: approvals)
        monkeypatch.setattr(
            "neurova.security.governance.get_governance",
            lambda: GovernancePolicy(ask_on_high=True),
        )
        agent = MagicMock()
        agent.user_id = "u1"
        agent.agent_id = "a1"
        executor = ToolExecutor(agent)
        executor.on_tool_executed = MagicMock()
        return executor, approvals

    def test_registered_in_builtin_schemas(self):
        from neurova.builtin_tools import get_builtin_tool_params

        assert get_builtin_tool_params("run_scripted_workflow") is not None

    def test_script_calls_tool_through_governance(self, monkeypatch, tmp_path):
        executor, _approvals = self._executor(monkeypatch, tmp_path)
        note = tmp_path / "note.txt"
        note.write_text("脚本读到我了", encoding="utf-8")
        script = (
            "async def main(ctx):\n"
            f"    r = await ctx.callTool('file_read', {{'file_path': {str(note)!r}}})\n"
            "    ctx.log('读到了')\n"
        )

        result = asyncio.run(executor._execute_scripted_workflow({"script": script}))

        assert result["success"] is True
        assert result["logs"] == ["读到了"]
        assert result["run_id"].startswith("scripted_")

    def test_invalid_script_rejected(self, monkeypatch, tmp_path):
        executor, _approvals = self._executor(monkeypatch, tmp_path)
        result = asyncio.run(
            executor._execute_scripted_workflow({"script": "import os"})
        )
        assert result["success"] is False
        assert result["errors"]


class TestScriptAnalysis:
    """P3（蜂群对照 #7）：静态分析——诊断码 + 四图（site/causality/flow/handoff）"""

    def test_analyze_valid_script_four_graphs(self):
        from neurova.workflow.scripted import analyzeScript

        script = (
            "async def main(ctx):\n"
            "    a = await ctx.callTool('file_read', {'p': 1})\n"
            "    if a:\n"
            "        b = await ctx.callTool('web_search', {'q': a})\n"
            "    for i in range(3):\n"
            "        c = await ctx.callTool('t3', {'x': b})\n"
        )
        analysis = analyzeScript(script)
        assert analysis["ok"] is True and analysis["diagnostics"] == []
        sites = analysis["graphs"]["sites"]
        assert [s["tool"] for s in sites] == ["file_read", "web_search", "t3"]
        assert sites[0]["produces"] == "a" and sites[0]["line"] == 2
        # 因果：b 消费 a、c 消费 b
        edges = {(e["from_seq"], e["to_seq"], e["via"]) for e in analysis["graphs"]["causality"]}
        assert (1, 2, "a") in edges and (2, 3, "b") in edges
        # 控制流：1 分支 + 1 循环
        assert analysis["graphs"]["flow"] == {"loops": 1, "branches": 1, "tryBlocks": 0, "awaits": 3}
        # 交接链按序
        handoff = analysis["graphs"]["handoff"]
        assert [h["seq"] for h in handoff] == [1, 2, 3]
        assert handoff[1]["consumes"] == ["a"] and handoff[1]["produces"] == "b"

    def test_analyze_diagnostics_carry_codes(self):
        from neurova.workflow.scripted import analyzeScript

        analysis = analyzeScript("import os\nasync def main(ctx):\n    eval('1')\n    x = ctx.__class__\n")
        assert analysis["ok"] is False
        codes = {d["code"] for d in analysis["diagnostics"]}
        assert 9002 in codes and 9006 in codes and 9005 in codes
        assert all("message" in d for d in analysis["diagnostics"])

    def test_analyze_missing_main_code_9004(self):
        from neurova.workflow.scripted import analyzeScript

        analysis = analyzeScript("x = 1")
        assert analysis["ok"] is False
        assert any(d["code"] == 9004 for d in analysis["diagnostics"])

    def test_validate_and_analyze_share_one_walk(self):
        """同一脚本两口径一致：validate 的文案即 analyze 诊断的 message（单一事实源）"""
        from neurova.workflow.scripted import analyzeScript, validateScript

        bad = "async def main(ctx):\n    open('/etc/passwd')\n"
        msgs = validateScript(bad)
        diags = analyzeScript(bad)["diagnostics"]
        assert msgs == [d["message"] for d in diags]

    def test_engine_failure_carries_analysis(self, tmp_path):
        journal = WorkflowJournal("analysis-fail")

        async def callTool(name, params):
            return {"success": True}

        result = asyncio.run(
            runScriptedWorkflowSubprocess("import os\nx = 1", callTool, journal)
        )
        assert result["success"] is False
        analysis = result["analysis"]
        assert analysis["ok"] is False
        assert any(d["code"] == 9002 for d in analysis["diagnostics"])
