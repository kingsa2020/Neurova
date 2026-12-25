# -*- coding: utf-8 -*-
"""中断轮落点必须保留“继续哪件任务”的锚点（未完成目标/计划/在途工具）。

根因（本次修复）：
- `failed_turn_landing.landFailedTurn` 在取消/失败时只写
  `⚠️ 本轮被中止…` + `partial_reply[-4000:]`（且 partial 只含已流式正文）；
- 模型推理/计划不在恢复面，`update_plan` 结果只是普通工具记录；
- 工具批等全部批次跑完才统一 `append_tool_messages`，取消命中批中时本轮
  已完成批次的记录也一条不落账，在途调用参数更是完全丢失；
- 下一轮用户说「继续」时上下文里没有任何“未完成态”可接。

本文件钉四件事：
1. 中断/失败落点的正文携带目标（turn goal）、最新计划、在途工具调用；
2. `update_plan` 成功即写入轮次计划槽（唯一来源，供落点/后续读）；
3. `handle_tool_calls` 在批执行前登记在途调用、批次完成后即刻回装记录
   （中断在下一批时，前一批结果不丢；在途批参数留在待续状态里）；
4. 无锚点时落点正文保持原样（不凭空造字段）。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from neurova.agent.failed_turn_landing import landFailedTurn
from neurova.core import turn_context as tc


@pytest.fixture(autouse=True)
def _cleanTurnAnchor():
    tc.resetTurnExecutionAnchor()
    yield
    tc.resetTurnExecutionAnchor()


class _FakePost:
    def __init__(self):
        self.reply = ""

    async def _step_save_session(self, user_input, reply, *args, **kwargs):
        self.reply = reply


def _runLanding(exc, partial=""):
    post = _FakePost()
    pipeline = SimpleNamespace(post_chat_pipeline=post)
    ctx = SimpleNamespace(
        post_chat_ran=False,
        save_memory=True,
        partial_reply=partial,
        user_input="整理项目",
        session_id="sess-1",
        metadata=None,
        user_message_persisted=True,
        writer_claim=None,
    )
    asyncio.run(landFailedTurn(pipeline, ctx, exc))
    return post.reply


class TestLandingCarriesUnfinishedState:
    def test_cancelLandingCarriesGoalPlanAndPendingTool(self):
        tc.set_turn_goal({
            "statement": "整理项目文件并产出清单",
            "successCriteria": ["清单完整"],
        })
        tc.setTurnPlanState(
            [
                {"step": "扫描目录", "status": "completed"},
                {"step": "汇总清单", "status": "in_progress"},
            ],
            "继续汇总",
        )
        tc.setTurnPendingToolCalls([
            {"tool_name": "file_read", "arguments": '{"file_path":"README.md"}'}
        ])

        reply = _runLanding(asyncio.CancelledError(), partial="已扫描 3 个目录")

        assert "本轮被中止" in reply
        assert "整理项目文件并产出清单" in reply, f"目标未随落点带出：{reply}"
        assert "汇总清单" in reply, f"最新计划未随落点带出：{reply}"
        assert "file_read" in reply and "README.md" in reply, f"在途工具未带出：{reply}"
        assert "已扫描 3 个目录" in reply

    def test_failureLandingCarriesAnchorToo(self):
        tc.setTurnPlanState([{"step": "校验结果", "status": "in_progress"}])
        tc.setTurnPendingToolCalls([
            {"tool_name": "shell_exec", "arguments": '{"cmd":"ls"}'}
        ])

        reply = _runLanding(RuntimeError("upstream 5xx"))

        assert "未能生成回复" in reply
        assert "校验结果" in reply and "shell_exec" in reply

    def test_withoutAnchorKeepsOldShape(self):
        reply = _runLanding(asyncio.CancelledError())
        assert "本轮被中止" in reply
        assert "部分内容" not in reply


class TestUpdatePlanRecordsTurnState:
    def test_updatePlanStoresTurnPlanState(self):
        from neurova.tool_executor import ToolExecutor

        executor = ToolExecutor.__new__(ToolExecutor)
        result = asyncio.run(
            executor._execute_update_plan({
                "plan": [
                    {"step": "扫描目录", "status": "completed"},
                    {"step": "汇总清单", "status": "in_progress"},
                ],
                "explanation": "进入汇总",
            })
        )

        assert result.get("success") is True, result
        state = tc.getTurnPlanState()
        assert state and state["plan"] == [
            {"step": "扫描目录", "status": "completed"},
            {"step": "汇总清单", "status": "in_progress"},
        ]
        assert "进入汇总" in str(state.get("explanation") or "")

    def test_invalidPlanDoesNotOverwritePreviousState(self):
        from neurova.tool_executor import ToolExecutor

        tc.setTurnPlanState([{"step": "原计划", "status": "in_progress"}])
        executor = ToolExecutor.__new__(ToolExecutor)
        result = asyncio.run(
            executor._execute_update_plan({"plan": [{"step": "", "status": "pending"}]})
        )

        assert result.get("success") is False
        state = tc.getTurnPlanState()
        assert state and state["plan"] == [{"step": "原计划", "status": "in_progress"}]


def _probeLoop(appended):
    from neurova.agent.loops.openai_loop import OpenAILoop

    agent = SimpleNamespace(
        llm_client=None,
        config=SimpleNamespace(name="probe", llm_model="gpt-4o"),
        current_session_id="",
        _tool_messages_list=[],
        skill_registry=None,
        _skill_registry=None,
        tool_router=None,
        tool_memory=None,
        tool_lifecycle=None,
        skill_packer=None,
        set_current_reasoning=lambda text: None,
        append_tool_messages=lambda records: appended.extend(records or []),
    )
    return OpenAILoop(agent)


def _call(call_id: str, name: str, arguments: str = "{}"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


class TestHandleToolCallsPendingAnchor:
    def test_pendingShowsInFlightCallsChosenByAgentLoop(self):
        appended: list = []
        loop = _probeLoop(appended)
        observed = {}

        async def stubUnit(tool_call):
            observed["pending"] = tc.getTurnPendingToolCalls()
            return (
                {"role": "tool", "tool_call_id": "c1", "name": "t_probe", "content": "ok"},
                [{"type": "tool_result", "tool_name": "t_probe", "tool_call_id": "c1", "result": "ok", "success": True}],
            )

        loop._executeToolCallUnit = stubUnit

        asyncio.run(loop.handle_tool_calls([_call("c1", "t_probe", '{"x":1}')], []))

        pending = observed.get("pending") or []
        assert pending and pending[0].get("tool_name") == "t_probe", (
            f"执行期未登记在途工具调用：{pending}"
        )
        assert "x" in str(pending[0].get("arguments") or "")
        assert tc.getTurnPendingToolCalls() == [], "正常完成后在途状态必须清空"

    def test_cancelKeepsPendingAndPreviousBatchRecords(self):
        """两批：第一批完成即回装；第二批取消 → 第一批记录已在账，第二批留在途。"""
        appended: list = []
        loop = _probeLoop(appended)

        async def stubUnit(tool_call):
            name = (tool_call.get("function") or {}).get("name")
            if name == "t_second":
                raise asyncio.CancelledError()
            return (
                {"role": "tool", "tool_call_id": "c1", "name": "t_first", "content": "ok"},
                [{"type": "tool_call", "tool_name": "t_first", "tool_call_id": "c1"},
                 {"type": "tool_result", "tool_name": "t_first", "tool_call_id": "c1", "result": "ok", "success": True}],
            )

        loop._executeToolCallUnit = stubUnit
        calls = [_call("c1", "t_first"), _call("c2", "t_second", '{"cmd":"ls"}')]

        with pytest.raises(asyncio.CancelledError):
            asyncio.run(loop.handle_tool_calls(calls, []))

        assert any(r.get("tool_name") == "t_first" for r in appended), (
            f"取消在第二批时，第一批工具记录丢失：{appended}"
        )
        pending = tc.getTurnPendingToolCalls()
        assert pending and pending[0].get("tool_name") == "t_second", (
            f"取消时在途批次的调用未保留：{pending}"
        )
