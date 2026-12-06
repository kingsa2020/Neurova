# -*- coding: utf-8 -*-
"""J7 未核实动作索引 + 完成证据。

锁定：
- 只收 unverifiable/suspected_noop/outcome_unknown；confirmed/refused 不进；
- 按 (tenant, session) 隔离，按 action_id 清账；
- computer_status 回带未核实计数；
- computer_verify(allPassed=true, resolves=[...]) 清账，失败时保留。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from neurova.computer_use import verification_ledger


@pytest.fixture(autouse=True)
def _reset_ledger():
    verification_ledger.resetForTest()
    yield
    verification_ledger.resetForTest()


def _receipt(effect):
    return {"route": "uia", "effect": effect, "delivery": "background"}


def test_records_only_unverified_effects():
    assert verification_ledger.record(
        "t1", "s1", tool="computer_click_element",
        actionResult=_receipt("unverifiable"), actionId="a1",
    )
    assert verification_ledger.count("t1", "s1") == 1
    assert verification_ledger.record(
        "t1", "s1", tool="computer_click_element",
        actionResult=_receipt("confirmed"), actionId="a2",
    ) == {}
    assert verification_ledger.count("t1", "s1") == 1


def test_tenant_session_isolation_and_resolve():
    verification_ledger.record(
        "t1", "s1", tool="computer_click", actionResult=_receipt("suspected_noop"),
        actionId="a1",
    )
    verification_ledger.record(
        "t2", "s1", tool="computer_click", actionResult=_receipt("suspected_noop"),
        actionId="a1",
    )
    assert verification_ledger.count("t1", "s1") == 1
    assert verification_ledger.count("t2", "s1") == 1
    resolved = verification_ledger.resolveActions("t1", "s1", ["a1"])
    assert resolved == ["a1"]
    assert verification_ledger.count("t1", "s1") == 0
    assert verification_ledger.count("t2", "s1") == 1


def test_computer_status_reports_unverified(monkeypatch):
    from neurova.tool_layers.computer_insight_tools import ComputerInsightToolsMixin

    verification_ledger.record(
        "t1", "s1", tool="computer_click", actionResult=_receipt("outcome_unknown"),
        actionId="a1",
    )
    monkeypatch.setattr(
        "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
    )

    class Dummy(ComputerInsightToolsMixin):
        def __init__(self):
            self._agent = SimpleNamespace(current_session_id="s1")

        def _agent_identity(self):
            return "u1", "a1"

    result = asyncio.run(Dummy()._execute_computer_status({}))
    assert result["unverified_actions"] == 1
    assert result["unverified_recent"][0]["action_id"] == "a1"


def test_verify_resolves_clears_only_on_all_passed(monkeypatch):
    from neurova.tool_layers.computer_ocr_tools import ComputerOcrToolsMixin

    verification_ledger.record(
        "t1", "s1", tool="computer_click", actionResult=_receipt("unverifiable"),
        actionId="a1",
    )
    monkeypatch.setattr(
        "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
    )

    class Dummy(ComputerOcrToolsMixin):
        def __init__(self, all_passed):
            self._agent = SimpleNamespace(current_session_id="s1")
            self._all_passed = all_passed

        async def _evaluateVerifyConditions(self, conditions, **kwargs):
            return {"success": True, "allPassed": self._all_passed}

        async def _emit_computer_event(self, *args, **kwargs):
            return None

    failed = asyncio.run(
        Dummy(False)._execute_computer_verify(
            {"conditions": [{"type": "text_present", "value": "x"}], "resolves": ["a1"]}
        )
    )
    assert failed["unverified_remaining"] == 1
    assert verification_ledger.count("t1", "s1") == 1

    passed = asyncio.run(
        Dummy(True)._execute_computer_verify(
            {"conditions": [{"type": "text_present", "value": "x"}], "resolves": ["a1"]}
        )
    )
    assert passed["resolved_actions"] == ["a1"]
    assert verification_ledger.count("t1", "s1") == 0
