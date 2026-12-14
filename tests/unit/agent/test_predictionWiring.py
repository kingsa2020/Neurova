# -*- coding: utf-8 -*-
"""PHL-P0 接线：journaled 工具调用执行前落预测、执行后落结果。"""
from __future__ import annotations

import asyncio

from neurova.agent.prediction_ledger import loadPredictionRows


def _runFakeTool(tmp_path, monkeypatch, *, enabled: bool):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NEUROVA_TOOL_JOURNAL_DB", str(tmp_path / "journal.db"))
    if enabled:
        monkeypatch.setenv("NEUROVA_PHL_PREDICTIONS", "1")
    else:
        monkeypatch.delenv("NEUROVA_PHL_PREDICTIONS", raising=False)

    from neurova.core import tool_call_journal
    from neurova.core.turn_context import set_turn_tool_call_id

    class FakeExecutor:
        _agent = type("FakeAgent", (), {"current_session_id": "s1"})()

        async def _execute_single_tool(self, tool_name, params):
            return {"success": True, "tool": tool_name}

        @staticmethod
        def _result_is_success(result):
            return bool(result.get("success"))

    tool_call_journal.reset_tool_call_journal()
    set_turn_tool_call_id("call-phl-1")
    try:
        result = asyncio.run(
            tool_call_journal._runJournaledCall(
                FakeExecutor(), "dummy_phl_tool", {"a": 1}
            )
        )
    finally:
        tool_call_journal.reset_tool_call_journal()
        set_turn_tool_call_id(None)
    return result


def testJournaledCallRecordsPredictionAndOutcome(tmp_path, monkeypatch):
    result = _runFakeTool(tmp_path, monkeypatch, enabled=True)

    assert result["success"] is True
    rows = loadPredictionRows(tmp_path / "data" / "phl" / "predictions.jsonl")
    assert [row["kind"] for row in rows] == ["prediction", "outcome"]
    assert rows[0]["toolName"] == "dummy_phl_tool"
    assert rows[0]["heads"]["missingInfo"]["state"] == "unknown"
    assert rows[1]["success"] is True
    assert rows[1]["skipped"] is False


def testPredictionDisabledLeavesNoLedgerFile(tmp_path, monkeypatch):
    _runFakeTool(tmp_path, monkeypatch, enabled=False)

    assert not (tmp_path / "data" / "phl" / "predictions.jsonl").exists()
