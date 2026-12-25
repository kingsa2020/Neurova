# -*- coding: utf-8 -*-
"""模型上下文恢复窗口按「落盘消息」截断，不按展开后的 provider 条数硬切。

根因（本次修复）：
- `chat_lifecycle._restore_session_history` 调 `get_recent_model_context(max_messages=20)`；
- 旧实现先把每条 assistant 的 `metadata.tool_calls` 展开成 `1 + N` 条 provider 消息，
  再对**展开后的总条数**切 `messages[-20:]`；
- 一次长任务几十次工具调用就能把用户任务原文挤出窗口，甚至切掉 assistant 声明后
  触发 `while role == "tool": pop(0)` 把整段历史清空（20 次调用实测返回 0 条）。

本文件钉住新语义：
1. `max_messages` 计的是**落盘消息**（user/assistant 行），工具轮在选中之后才展开；
2. 截断起点必须落在 user 边界——不把 assistant 与它的任务起点 user 切开；
3. 重建出的工具轮仍然 provider 合法（tool_call_id 一一配对，无孤儿 tool 行）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def sm(tmp_path):
    from neurova.session_manager import SessionManager

    manager = SessionManager()
    manager._sessions_dir = Path(tmp_path) / "sessions"
    manager._sessions_dir.mkdir(parents=True, exist_ok=True)
    return manager


def _toolEntries(count: int, prefix: str = "call") -> list:
    """一轮工具调用的展示记录（call/result 成对，T-10a 之后的落盘形态）。"""
    entries = []
    for index in range(count):
        call_id = f"{prefix}_{index}"
        entries.append({
            "type": "tool_call",
            "tool_call_id": call_id,
            "tool_name": "file_read",
            "params": {"path": f"f{index}.txt"},
            "arguments": json.dumps({"path": f"f{index}.txt"}),
        })
        entries.append({
            "type": "tool_result",
            "tool_call_id": call_id,
            "tool_name": "file_read",
            "result": "ok",
            "success": True,
        })
    return entries


def _seedTurn(sm, agent_id, session_id, user_text, assistant_text, tool_calls=0, prefix="c"):
    sm.save_message(agent_id, session_id, "user", user_text, user_id="u-1")
    metadata = {"tool_calls": _toolEntries(tool_calls, prefix)} if tool_calls else None
    sm.save_message(
        agent_id, session_id, "assistant", assistant_text, metadata=metadata, user_id="u-1"
    )


def _assertProviderLegal(messages):
    declared = set()
    for message in messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                declared.add(call.get("id"))
        if message.get("role") == "tool":
            assert message.get("tool_call_id") in declared, (
                f"孤儿 tool 行（provider 400）：{message.get('tool_call_id')}"
            )


class TestWindowCountsStoredMessages:
    def test_twentyToolCallsTurnStillCarriesItsUserTask(self, sm):
        """被中断轮带 20 次工具调用：恢复结果不能为空，user 任务原文必须在。"""
        sm.save_message(
            "a", "sess-20", "user", "请整理项目文件并输出清单", user_id="u-1"
        )
        sm.save_message(
            "a", "sess-20", "assistant",
            "⚠️ 本轮被中止（未生成回复）：cancelled",
            metadata={"tool_calls": _toolEntries(20, "c20")},
            user_id="u-1",
        )

        messages = sm.get_recent_model_context("a", "sess-20", max_messages=20)

        assert messages, "20 次工具调用的会话恢复成空——整段历史被硬窗清掉"
        assert any(
            m.get("role") == "user" and "请整理项目文件" in str(m.get("content"))
            for m in messages
        ), f"用户任务原文被挤出窗口：{[(m.get('role'), str(m.get('content'))[:30]) for m in messages[:4]]}"
        assert sum(1 for m in messages if m.get("role") == "tool") == 20
        _assertProviderLegal(messages)

    def test_windowCountsStoredEntries_notExpandedToolRows(self, sm):
        """3 轮 × 8 次工具调用 = 6 条落盘消息（在 20 窗口内），展开后 >20 也不得丢。"""
        for index in range(3):
            _seedTurn(
                sm, "a", "sess-3x8",
                f"任务{index}：读写一批文件",
                f"完成{index}",
                tool_calls=8,
                prefix=f"c{index}",
            )

        messages = sm.get_recent_model_context("a", "sess-3x8", max_messages=20)

        userTasks = [
            str(m.get("content")) for m in messages
            if m.get("role") == "user" and "任务" in str(m.get("content"))
        ]
        assert len(userTasks) == 3, f"早期 user 消息被按展开条数挤出：{userTasks}"
        assert sum(1 for m in messages if m.get("role") == "tool") == 24
        _assertProviderLegal(messages)

    def test_truncationStartsAtUserBoundary(self, sm):
        """截断点落在 assistant 上时回退到它的任务起点 user，不产生“没头”的一轮。"""
        _seedTurn(sm, "a", "sess-boundary", "第一问", "答一")
        _seedTurn(sm, "a", "sess-boundary", "第二问", "答二")
        _seedTurn(sm, "a", "sess-boundary", "第三问", "答三")

        messages = sm.get_recent_model_context("a", "sess-boundary", max_messages=3)

        assert messages and messages[0].get("role") == "user", (
            f"窗口起点不是 user：{[m.get('role') for m in messages]}"
        )
        assert "第二问" in str(messages[0].get("content"))
        assert any(
            m.get("role") == "assistant" and "答二" in str(m.get("content"))
            for m in messages
        )
