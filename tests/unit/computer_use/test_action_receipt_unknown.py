# -*- coding: utf-8 -*-
"""J1 动作收据闭合（参照系 AI×AJ 合流计划 2026-12-04）。

锁定四件事：
1. `action_result` 封闭词表新增 `outcome_unknown`，且不变式拒绝 evidence；
2. journal 未知拦截回带 `action_id`，计算机工具可补统一收据；
3. `computer_action_status` 已注册（schema + dispatch）且按 action_id 查询；
4. 查询按当前用户/会话语义隔离（跨用户查不到）。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest


class TestOutcomeUnknownEffect:
    def test_outcome_unknown_buildable(self):
        from neurova.computer_use import action_result as ar

        result = ar.build(route="uia", effect="outcome_unknown", delivery="background")
        assert result["effect"] == "outcome_unknown"
        assert result["route"] == "uia"
        assert result["delivery"] == "background"
        assert result["action_sent"] is True
        assert "evidence" not in result
        assert "refusal_code" not in result

    def test_outcome_unknown_forbids_evidence(self):
        from neurova.computer_use import action_result as ar

        with pytest.raises(ar.ActionResultError):
            ar.build(
                route="uia",
                effect="outcome_unknown",
                delivery="background",
                evidence=["value_readback"],
            )

    def test_outcome_unknown_constructor(self):
        from neurova.computer_use import action_result as ar

        result = ar.outcomeUnknown("global_input", "foreground")
        assert result["effect"] == "outcome_unknown"
        assert result["delivery"] == "foreground"


class TestAttachUnknownReceipt:
    def test_global_tool_gets_outcome_unknown_receipt(self):
        from neurova.computer_use.action_result import attachOutcomeUnknown

        blocked = {"code": "tool_result_unknown", "journal_id": 7}
        out = attachOutcomeUnknown("computer_click", blocked, "call-1")

        assert out["action_id"] == "call-1"
        assert out["journal_id"] == 7
        assert out["action_result"]["effect"] == "outcome_unknown"
        assert out["action_result"]["route"] == "global_input"
        assert out["action_result"]["delivery"] == "foreground"

    def test_shell_tool_gets_shell_route(self):
        from neurova.computer_use.action_result import attachOutcomeUnknown

        out = attachOutcomeUnknown(
            "computer_shell", {"code": "tool_result_unknown", "journal_id": 8}, "call-2"
        )
        assert out["action_result"]["route"] == "shell"
        assert out["action_result"]["delivery"] == "not_applicable"

    def test_unknown_tool_not_decorated(self):
        from neurova.computer_use.action_result import attachOutcomeUnknown

        out = attachOutcomeUnknown("memory_search", {"code": "tool_result_unknown"}, "c")
        assert "action_result" not in out

    def test_non_unknown_result_not_decorated(self):
        from neurova.computer_use.action_result import attachOutcomeUnknown

        out = attachOutcomeUnknown("computer_click", {"success": True}, "c")
        assert "action_result" not in out


class TestJournalActionId:
    def test_journal_unknown_blocked_carries_action_id(self, tmp_path):
        from neurova.core.tool_call_journal import ToolCallJournal, computeKey

        journal = ToolCallJournal(db_path=tmp_path / "journal.db")
        try:
            calls = []

            async def invoke():
                calls.append(1)
                raise ConnectionError("connection reset by peer")

            key = computeKey("computer_click", {"x": 1, "y": 2}, "u:s", "call-1")
            with pytest.raises(ConnectionError):
                asyncio.run(
                    journal.run(
                        key,
                        "computer_click",
                        "u:s",
                        invoke,
                        is_success=lambda r: True,
                        owner="call-1",
                    )
                )
            blocked = asyncio.run(
                journal.run(
                    key,
                    "computer_click",
                    "u:s",
                    invoke,
                    is_success=lambda r: True,
                    owner="call-1",
                )
            )
            assert len(calls) == 1
            assert blocked["code"] == "tool_result_unknown"
            assert blocked["action_id"] == "call-1"
        finally:
            journal.close()

    def test_journal_get_by_owner_and_id(self, tmp_path):
        from neurova.core.tool_call_journal import ToolCallJournal

        journal = ToolCallJournal(db_path=tmp_path / "journal.db")
        try:
            entry, _ = journal.begin("k1", "computer_click", scope="u:s", owner="call-1")
            journal.settle(entry.id, "unknown", owner="call-1")
            by_owner = journal.get_by_owner("u:s", "call-1")
            by_id = journal.get_by_id(entry.id, "u:s")
            assert by_owner is not None and by_owner.id == entry.id
            assert by_id is not None and by_id.status == "unknown"
            assert journal.get_by_owner("other:s", "call-1") is None
        finally:
            journal.close()


class TestRetryGateReceipt:
    def test_suppressed_retry_carries_previous_action_id(self, tmp_path, monkeypatch):
        """同参重试被 U11 闸拦下时，也要回带上一单的 action_id 与未知收据。"""
        from neurova.core import tool_call_journal
        from neurova.core.identity_context import clear_request_user_id, set_request_user_id
        from neurova.core.turn_context import set_turn_tool_call_id
        from neurova.tool_executor import ToolExecutor

        monkeypatch.setenv("NEUROVA_TOOL_JOURNAL_DB", str(tmp_path / "journal.db"))
        tool_call_journal.reset_tool_call_journal()
        set_request_user_id("u1")
        set_turn_tool_call_id("call-1")
        ex = ToolExecutor(
            SimpleNamespace(current_session_id="s1", current_user_id="u1", config=None)
        )

        async def fake_single(tool_name, params, skip_governance=False):
            raise TimeoutError("timed out waiting for tool result")

        ex._execute_single_tool = fake_single
        try:
            with pytest.raises(TimeoutError):
                asyncio.run(ex.execute("computer_click", {"x": 1, "y": 2}))
            blocked = asyncio.run(ex.execute("computer_click", {"x": 1, "y": 2}))
        finally:
            set_turn_tool_call_id(None)
            clear_request_user_id()
            tool_call_journal.reset_tool_call_journal()

        assert blocked["error_code"] == "TOOL_RETRY_SUPPRESSED"
        assert blocked["action_id"] == "call-1"
        assert blocked["action_result"]["effect"] == "outcome_unknown"
        assert blocked["action_result"]["route"] == "global_input"


class TestActionStatusTool:
    def test_tool_registered_in_schema_and_dispatch(self):
        from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
        from neurova.tool_layers.tool_executor_impl import ToolExecutor

        assert "computer_action_status" in COMPUTER_SCHEMAS
        assert (
            ToolExecutor._builtin_dispatch.get("computer_action_status")
            == "_execute_computer_action_status"
        )
        schema = COMPUTER_SCHEMAS["computer_action_status"]
        assert schema["capability"]["readOnly"] is True

    def test_query_by_action_id(self, tmp_path, monkeypatch):
        from neurova.core import tool_call_journal
        from neurova.core.tool_call_journal import ToolCallJournal
        from neurova.tool_layers.computer_insight_tools import ComputerInsightToolsMixin

        journal = ToolCallJournal(db_path=tmp_path / "journal.db")
        entry, _ = journal.begin("k1", "computer_click", scope="u1:s1", owner="call-1")
        journal.settle(entry.id, "unknown", owner="call-1")
        monkeypatch.setattr(tool_call_journal, "get_tool_call_journal", lambda: journal)

        class Dummy(ComputerInsightToolsMixin):
            def __init__(self):
                self._agent = SimpleNamespace(current_session_id="s1")

            def _agent_identity(self):
                return "u1", "a1"

        try:
            result = asyncio.run(
                Dummy()._execute_computer_action_status({"action_id": "call-1"})
            )
        finally:
            journal.close()

        assert result["success"] is True
        assert result["found"] is True
        assert result["status"] == "unknown"
        assert result["effect"] == "outcome_unknown"
        assert result["action_id"] == "call-1"

    def test_query_cross_user_returns_not_found(self, tmp_path, monkeypatch):
        from neurova.core import tool_call_journal
        from neurova.core.tool_call_journal import ToolCallJournal
        from neurova.tool_layers.computer_insight_tools import ComputerInsightToolsMixin

        journal = ToolCallJournal(db_path=tmp_path / "journal.db")
        entry, _ = journal.begin("k1", "computer_click", scope="u1:s1", owner="call-1")
        journal.settle(entry.id, "unknown", owner="call-1")
        monkeypatch.setattr(tool_call_journal, "get_tool_call_journal", lambda: journal)

        class Dummy(ComputerInsightToolsMixin):
            def __init__(self):
                self._agent = SimpleNamespace(current_session_id="s1")

            def _agent_identity(self):
                return "u2", "a1"

        try:
            result = asyncio.run(
                Dummy()._execute_computer_action_status({"action_id": "call-1"})
            )
        finally:
            journal.close()

        assert result["success"] is True
        assert result["found"] is False
