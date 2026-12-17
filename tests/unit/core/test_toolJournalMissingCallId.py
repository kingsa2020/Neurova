# -*- coding: utf-8 -*-
"""A05-01 红灯：工具账本不得要求调用方提供请求级 call ID。

根因：`_runJournaledCallCore` 对非只读工具要求 `get_turn_tool_call_id()` 非空，
否则直接返回 `tool_call_id_missing`；而全仓唯一写点是原生工具轮 worker。
REST `/tools/execute`、肌肉记忆自动执行、本体动作、CUA 评测等入口不经过该写点
→ 非只读工具被 100% 拒执行。修复后无 call ID 时生成“本次调用级”唯一 ID，
每次调用独立记账、不复用旧结果；原生工具轮仍用其显式 call ID 支持同 key 重放。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest


@pytest.fixture()
def journalEnv(monkeypatch, tmp_path):
    from neurova.core import tool_call_journal
    from neurova.core.identity_context import clear_request_user_id, set_request_user_id
    from neurova.core.turn_context import set_turn_tool_call_id

    monkeypatch.setenv("NEUROVA_TOOL_JOURNAL_DB", str(tmp_path / "journal.db"))
    tool_call_journal.reset_tool_call_journal()
    set_turn_tool_call_id(None)
    set_request_user_id("u-a0501")
    yield
    set_turn_tool_call_id(None)
    clear_request_user_id()
    tool_call_journal.reset_tool_call_journal()


def _makeExecutor(monkeypatch, calls):
    from neurova.tool_executor import ToolExecutor

    ex = ToolExecutor(SimpleNamespace(current_session_id="sess-a0501"))

    async def fakeSingle(tool_name, params, skip_governance=False):
        calls.append((tool_name, dict(params)))
        return {"success": True, "tool": tool_name, "n": len(calls)}

    monkeypatch.setattr(ex, "_execute_single_tool", fakeSingle)
    # 未知能力 → 保守按非只读记账（等价写工具）
    monkeypatch.setattr(
        "neurova.agent.tool_coordinator.resolveToolCapability", lambda name: None
    )
    return ex


def testMissingCallIdExecutesAndEachCallIsIndependent(monkeypatch, journalEnv):
    calls = []
    ex = _makeExecutor(monkeypatch, calls)

    first = asyncio.run(ex.execute("gmail_send", {"to": "a@b.c"}))
    second = asyncio.run(ex.execute("gmail_send", {"to": "a@b.c"}))

    assert first.get("code") != "tool_call_id_missing", first
    assert first.get("error") is None and first.get("success") is True, first
    assert second.get("error") is None and second.get("success") is True, second
    assert second.get("replayed") is None, "无显式 call ID 的二次同参调用复用了旧结果"
    assert len(calls) == 2, f"两次真实调用应各执行一次，实际 {len(calls)}"

    from neurova.core.turn_context import get_turn_tool_call_id

    assert get_turn_tool_call_id() is None, "自动生成的 call ID 执行完必须清理，避免污染下一次调用"


def testExplicitCallIdStillReplays(monkeypatch, journalEnv):
    from neurova.core.turn_context import set_turn_tool_call_id

    calls = []
    ex = _makeExecutor(monkeypatch, calls)
    set_turn_tool_call_id("native-call-1")
    first = asyncio.run(ex.execute("gmail_send", {"to": "a@b.c"}))
    second = asyncio.run(ex.execute("gmail_send", {"to": "a@b.c"}))
    set_turn_tool_call_id(None)

    assert first.get("success") is True and second.get("replayed") is True
    assert len(calls) == 1, "原生工具轮同一显式 call ID 的重放语义被破坏"


def testRestToolExecuteEndpointNotRejectedByJournal(monkeypatch, journalEnv):
    from neurova.api.endpoints import tool_layers
    from neurova.api.endpoints.tool_layers import ToolExecuteRequest, execute_tool

    calls = []
    ex = _makeExecutor(monkeypatch, calls)

    class _EmptyEngine:
        def get_tool(self, name):
            return None

    monkeypatch.setattr(tool_layers, "get_tool_engine", lambda: _EmptyEngine())
    monkeypatch.setattr(
        "neurova.api.endpoints.get_agent_instance",
        lambda: SimpleNamespace(tool_executor=ex),
    )

    user = {"user_id": "u-a0501", "username": "alice", "role": "admin", "neuser_id": "u-a0501"}
    body = ToolExecuteRequest(tool_name="gmail_send", arguments={"to": "a@b.c"})
    r1 = asyncio.run(execute_tool(body, current_user=user))
    r2 = asyncio.run(execute_tool(body, current_user=user))

    assert r1["code"] == 0, f"REST 写工具被账本拒执行：{r1}"
    assert r2["code"] == 0, r2
    assert len(calls) == 2, f"REST 两次调用应各执行一次，实际 {len(calls)}"
    assert r2["data"]["result"].get("replayed") is None, "REST 二次调用复用了旧结果"
