# -*- coding: utf-8 -*-
"""P2：CUA 历史/失败记忆（读既有 desktop_audit，不新建记忆库）。"""

import pytest

from neurova.security.desktop_audit import DesktopAuditStore
from neurova.tool_layers.tool_executor_impl import ToolExecutor


def _success(tool="computer_click_element"):
    return {"success": True, "action_result": {
        "route": "uia", "effect": "confirmed", "delivery": "background",
        "evidence": ["window_change"],
    }}


def _failure(tool="computer_click_element", code="stale_generation"):
    return {"success": False, "error": "expired", "action_result": {
        "route": "uia", "effect": "refused", "delivery": "not_applicable",
        "refusal_code": code,
    }}


@pytest.fixture()
def insight(monkeypatch):
    store = DesktopAuditStore(":memory:")
    store.record_computer_action("computer_click_element", {"index": 1}, _success(),
                                 duration_ms=5, user_id="alice", agent_id="agent1",
                                 session_id="s1")
    store.record_computer_action("computer_click_element", {"index": 2}, _success(),
                                 duration_ms=6, user_id="alice", agent_id="agent1",
                                 session_id="s1")
    store.record_computer_action("computer_click_element", {"index": 9},
                                 _failure(code="stale_generation"), duration_ms=7,
                                 user_id="alice", agent_id="agent1", session_id="s1")
    store.record_computer_action("computer_click_element", {"index": 9},
                                 _failure(code="stale_generation"), duration_ms=8,
                                 user_id="alice", agent_id="agent1", session_id="s1")
    store.record_computer_action("computer_type", {"text": "x"},
                                 _failure(code="background_unavailable"), duration_ms=9,
                                 user_id="alice", agent_id="agent1", session_id="s2")
    store.record_computer_action("computer_click", {"x": 1, "y": 2}, _success(),
                                 duration_ms=3, user_id="bob", agent_id="agent2",
                                 session_id="s3")
    monkeypatch.setattr("neurova.security.desktop_audit.get_desktop_audit_store",
                        lambda: store)
    inst = ToolExecutor.__new__(ToolExecutor)
    monkeypatch.setattr(ToolExecutor, "_agent_identity", lambda self: ("alice", "agent1"))
    return inst, store


class TestComputerHistory:
    @pytest.mark.asyncio
    async def test_lists_only_current_user(self, insight):
        inst, _store = insight
        out = await inst._execute_computer_history({})
        assert out["success"] is True
        assert out["count"] == 5
        assert all(item["user_id"] == "alice" for item in out["actions"])

    @pytest.mark.asyncio
    async def test_filters_tool_session_and_success(self, insight):
        inst, _store = insight
        out = await inst._execute_computer_history({
            "tool": "computer_type", "session_id": "s2", "success": False,
        })
        assert out["count"] == 1
        assert out["actions"][0]["tool_name"] == "computer_type"
        assert out["actions"][0]["success"] is False

    @pytest.mark.asyncio
    async def test_requires_identity(self, insight, monkeypatch):
        inst, _store = insight
        monkeypatch.setattr(ToolExecutor, "_agent_identity", lambda self: ("", ""))
        out = await inst._execute_computer_history({})
        assert out["success"] is False and out["code"] == "permission_required"


class TestFailureMemory:
    @pytest.mark.asyncio
    async def test_groups_by_tool_and_refusal(self, insight):
        inst, _store = insight
        out = await inst._execute_computer_failure_memory({})
        assert out["success"] is True and out["total_failures"] == 3
        patterns = {(p["tool"], p["refusal_code"]): p["count"] for p in out["patterns"]}
        assert patterns[("computer_click_element", "stale_generation")] == 2
        assert patterns[("computer_type", "background_unavailable")] == 1

    @pytest.mark.asyncio
    async def test_session_filter(self, insight):
        inst, _store = insight
        out = await inst._execute_computer_failure_memory({"session_id": "s1"})
        assert out["total_failures"] == 2
        assert {p["refusal_code"] for p in out["patterns"]} == {"stale_generation"}


class TestRegistration:
    def test_registered_everywhere(self):
        from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
        from neurova.builtin_tools import _BUILTIN_SCHEMAS
        from neurova.tool_layers.computer_tools import (
            _COMPUTER_TOOL_PARAM_KEYS,
            COMPUTER_USE_TOOLS,
        )

        for name in ("computer_history", "computer_failure_memory"):
            assert name in COMPUTER_USE_TOOLS
            assert name in _COMPUTER_TOOL_PARAM_KEYS
            assert name in _BUILTIN_SCHEMAS
            assert name in COMPUTER_SCHEMAS
            assert name in ToolExecutor._builtin_dispatch
