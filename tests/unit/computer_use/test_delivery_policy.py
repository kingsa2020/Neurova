# -*- coding: utf-8 -*-
"""J3 投递策略与用户在场（user_control / foreground grant / computer_status）。

契约：
- 用户在场（idle < 阈值）且无授权 → 前台输入拒绝 user_control；后台 UIA 照常；
- 空闲达阈值或显式授权 → 前台放行；
- 活动探测不可用（None）→ 前台要求授权（fail-closed 只落在抢输入侧）；
- 回滚开关 NEUROVA_CU_USER_PRESENCE=off 直通旧的全局输入行为。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from neurova.computer_use import delivery_policy, user_activity
from tests.unit.computer_use.test_desktop_uia import FakeUIABackend, make_element


@pytest.fixture(autouse=True)
def _reset_policy(monkeypatch):
    delivery_policy.resetForTest()
    user_activity.resetForTest()
    monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "1")
    monkeypatch.delenv("NEUROVA_CU_USER_IDLE_SECONDS", raising=False)
    yield
    delivery_policy.resetForTest()
    user_activity.resetForTest()


def test_user_activity_from_injected_api():
    assert user_activity.lastInputAgeSeconds(api=lambda: 2.5) == 2.5
    assert user_activity.lastInputAgeSeconds(api=lambda: None) is None


def test_user_active_blocks_foreground():
    decision = delivery_policy.checkForeground("t1", "s1", idleSeconds=1.0)
    assert decision["allowed"] is False
    assert decision["code"] == "user_control"


def test_idle_allows_foreground():
    decision = delivery_policy.checkForeground("t1", "s1", idleSeconds=11.0)
    assert decision["allowed"] is True
    assert decision["reason"] == "idle"


def test_grant_allows_even_when_user_active():
    delivery_policy.grantForeground("t1", "s1", ttlSeconds=60, owner="u1")
    decision = delivery_policy.checkForeground("t1", "s1", idleSeconds=0.5)
    assert decision["allowed"] is True
    assert decision["reason"] == "grant"
    assert delivery_policy.revokeForeground("t1", "s1") is True
    assert delivery_policy.checkForeground("t1", "s1", idleSeconds=0.5)["allowed"] is False


def test_unknown_activity_requires_grant():
    user_activity.setForTest(None)
    decision = delivery_policy.checkForeground("t1", "s1", idleSeconds=None)
    assert decision["allowed"] is False
    assert decision["code"] == "permission_required"


def test_presence_off_rolls_back(monkeypatch):
    monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "off")
    decision = delivery_policy.checkForeground("t1", "s1", idleSeconds=0.1)
    assert decision["allowed"] is True
    assert decision["reason"] == "presence_disabled"


def test_status_fields():
    delivery_policy.grantForeground("t1", "s1", ttlSeconds=60, owner="u1")
    status = delivery_policy.status("t1", "s1", idleSeconds=3.0)
    assert status["presence_enabled"] is True
    assert status["idle_seconds"] == 3.0
    assert status["user_active"] is True
    assert status["grant_remaining_seconds"] > 0
    assert status["idle_timeout_seconds"] == delivery_policy.idleTimeoutSeconds()


def test_foreground_fallback_refused_while_user_active(monkeypatch):
    from neurova.computer_use import desktop_uia

    monkeypatch.setenv("NEUROVA_ALLOW_GLOBAL_INPUT", "1")
    monkeypatch.setattr(
        delivery_policy,
        "checkForeground",
        lambda tenant, session, idleSeconds=None: {
            "allowed": False, "code": "user_control",
            "reason": "user active", "idle_seconds": 0.5,
        },
    )
    backend = FakeUIABackend(
        elements=[make_element(invokable=False, togglable=False,
                               expandable=False, legacy_default=False)]
    )
    backend.post_click_ok = False
    mgr = desktop_uia.DesktopUIAManager(backend=backend)
    mgr.snapshot()
    result = mgr.click_element(index=0)
    assert result["success"] is False
    assert result["action_result"]["refusal_code"] == "user_control"
    assert ("global_click", "42.1.7", "left") not in backend.calls


def test_background_semantic_click_still_works_while_user_active(monkeypatch):
    from neurova.computer_use import desktop_uia

    monkeypatch.setattr(
        delivery_policy,
        "checkForeground",
        lambda tenant, session, idleSeconds=None: {
            "allowed": False, "code": "user_control", "reason": "user active",
        },
    )
    backend = FakeUIABackend(elements=[make_element(invokable=True)])
    mgr = desktop_uia.DesktopUIAManager(backend=backend)
    mgr.snapshot()
    result = mgr.click_element(index=0)
    assert result["success"] is True
    assert result["action_result"]["route"] in ("uia", "accessibility", "atspi")


def test_computer_status_registered_and_reads_state(monkeypatch):
    from neurova.builtin_tool_schemas import COMPUTER_SCHEMAS
    from neurova.tool_layers.tool_executor_impl import ToolExecutor
    from neurova.tool_layers.computer_insight_tools import ComputerInsightToolsMixin

    assert "computer_status" in COMPUTER_SCHEMAS
    assert ToolExecutor._builtin_dispatch.get("computer_status") == "_execute_computer_status"

    class Dummy(ComputerInsightToolsMixin):
        def __init__(self):
            self._agent = SimpleNamespace(current_session_id="s1")

        def _agent_identity(self):
            return "u1", "a1"

    monkeypatch.setattr(
        delivery_policy, "status",
        lambda tenant, session, idleSeconds=None: {
            "presence_enabled": True, "idle_seconds": 3.0, "user_active": True,
            "grant_remaining_seconds": 0.0,
            "idle_timeout_seconds": 10.0,
        },
    )
    result = asyncio.run(Dummy()._execute_computer_status({}))
    assert result["success"] is True
    assert result["presence"]["user_active"] is True
    assert "paused" in result
