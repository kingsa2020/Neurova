# -*- coding: utf-8 -*-
"""AS-1/2/3/6 生产咽喉接线补证：授权器/快批步骤/控制模式门实际走统一入口。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import desktop_pause
from neurova.computer_use import desktop_policy as dp
from neurova.computer_use import fast_batch as fb
from neurova.computer_use import hit_test as ht
from neurova.computer_use import protected_entry as pe
from neurova.computer_use import step_executor as se
from neurova.tool_executor import ToolExecutor


def _executor():
    inst = ToolExecutor.__new__(ToolExecutor)
    inst._agent = SimpleNamespace(
        config=SimpleNamespace(agent_id="a1"), _current_user_id="u1",
        current_session_id="s1",
    )
    return inst


def _plan(anchor=None):
    return fb.validateFastPlan(
        {"anchor": anchor or {"action": "type", "text": "hi"}, "followups": []},
        frame_id_checker=lambda s, f: (True, ""),
        sessionKey="s1",
        maxFollowups=7,
    )


class _FakeFastExec:
    _builtin_dispatch = {"computer_type": "_execute_computer_type"}

    def __init__(self):
        self.calls = []

    async def _execute_computer_type(self, params):
        self.calls.append(params)
        return {"success": True}


class TestPolicyFastPathWiring:
    def testAuthorizePlanRefusesPolicyAndBindsVersion(self, monkeypatch):
        monkeypatch.setenv(dp.POLICY_ENV, json.dumps({"blocked_actions": ["typing"]}))
        monkeypatch.delenv(ht.HIT_TEST_ENV, raising=False)
        auth, refusal = da.authorizePlan(
            _plan(), da.AuthorizationContext(tenant_id="t1", session_key="s1")
        )
        assert auth is None
        assert refusal["code"] == "policy_blocked"
        assert refusal["policy"]["reason"] == "action_blocked"

    def testRunStepDetectsPolicyVersionDrift(self, monkeypatch):
        monkeypatch.delenv(dp.POLICY_ENV, raising=False)
        monkeypatch.setattr(
            "neurova.core.app_settings.get_advanced_settings", lambda: {}
        )
        monkeypatch.setattr(
            "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad"
        )
        plan = _plan()
        auth, refusal = da.authorizePlan(
            plan, da.AuthorizationContext(tenant_id="t1", session_key="s1")
        )
        assert refusal is None and auth is not None and auth.policy_version
        step = plan.anchor
        receipt = se.StepReceipt(
            plan_digest=plan.digest, authorization_id=auth.auth_id,
            tenant_id="t1", session_key="s1", policy_version=auth.policy_version,
        )
        monkeypatch.setenv(dp.POLICY_ENV, json.dumps({"blocked_actions": ["typing"]}))
        ex = _FakeFastExec()
        out = asyncio.run(se.runStep(ex, step, receipt))
        assert out["success"] is False
        assert out["code"] == "policy_blocked"
        assert out["policy"]["reason"] == "policy_changed"
        assert ex.calls == []


class TestProtectedEntryWiring:
    def testAuthorizeSingleRefusesProtectedEntry(self, monkeypatch):
        monkeypatch.delenv(dp.POLICY_ENV, raising=False)
        monkeypatch.setattr(pe, "resetForTest", lambda: None)
        monkeypatch.setattr(
            pe, "readFocusedEntryEvidence",
            lambda backend=None, now=None: {
                "protected": True, "role": "edit", "name": "Password", "observedAt": 1.0,
            },
        )
        monkeypatch.setattr(
            "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad"
        )
        out = da.authorizeSingle(_executor(), "computer_type", {"text": "pw"})
        assert out is not None
        assert out["action_result"]["refusal_code"] == "protected_entry"
        assert out["protected_entry"]["role"] == "edit"

    def testRunStepRefusesProtectedEntryBeforeExec(self, monkeypatch):
        monkeypatch.delenv(dp.POLICY_ENV, raising=False)
        monkeypatch.setattr(pe, "resetForTest", lambda: None)
        monkeypatch.setattr(
            pe, "readFocusedEntryEvidence",
            lambda backend=None, now=None: {
                "protected": True, "role": "edit", "name": "Password", "observedAt": 1.0,
            },
        )
        monkeypatch.setattr(
            "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad"
        )
        monkeypatch.setattr(
            "neurova.core.app_settings.get_advanced_settings", lambda: {}
        )
        plan = _plan()
        auth, refusal = da.authorizePlan(
            plan, da.AuthorizationContext(tenant_id="t1", session_key="s1")
        )
        assert refusal is None and auth is not None
        receipt = se.StepReceipt(
            plan_digest=plan.digest, authorization_id=auth.auth_id,
            tenant_id="t1", session_key="s1", policy_version=auth.policy_version,
        )
        ex = _FakeFastExec()
        out = asyncio.run(se.runStep(ex, plan.anchor, receipt))
        assert out["success"] is False
        assert out["code"] == "protected_entry"
        assert ex.calls == []


class TestHitTestWiring:
    def testPreDispatchGateFailsClosedWhenHitTestRaises(self, monkeypatch):
        monkeypatch.setenv(dp.POLICY_ENV, json.dumps({"hit_test": True}))
        monkeypatch.setattr(
            ht, "preflightPointerAction",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("probe boom")),
        )
        gate = dp.preDispatchGate("computer_click", {"x": 1, "y": 1}, policy={"hit_test": True})
        assert gate is not None and gate["code"] == "hit_test_failed"

    def testAuthorizeSingleRefusesMismatchedHitTest(self, monkeypatch):
        monkeypatch.setenv(dp.POLICY_ENV, json.dumps({"hit_test": True}))
        monkeypatch.setattr(
            "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad"
        )
        monkeypatch.setattr(
            ht, "defaultProbes",
            lambda: {
                "point": lambda x, y: 200,
                "foreground": lambda: 100,
                "rect": lambda hwnd: (0, 0, 800, 600),
                "root": lambda h: h,
            },
        )
        out = da.authorizeSingle(_executor(), "computer_click", {"x": 10, "y": 10})
        assert out is not None
        assert out["action_result"]["refusal_code"] == "hit_test_failed"
        assert out["hit_test"]["reason"] == "hit_test_mismatch"


class TestGuideExecGate:
    def testControlModeGateRefusesGuideMutation(self, monkeypatch):
        from neurova.computer_use import control_mode as cm
        from neurova.core import turn_context

        cm.resetForTest()
        desktop_pause.resetForTest()
        turn_context.set_turn_identity("", session_id="s1")
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        monkeypatch.setattr(
            "neurova.computer_use.user_activity.lastInputAgeSeconds", lambda **kw: 999.0
        )
        monkeypatch.setattr(
            "neurova.core.app_settings.get_advanced_settings",
            lambda: {"desktop_control_mode": "operate", "desktop_control_mode_channels": {}},
        )
        cm.resetForTest()
        cm.setMode("t1", "s1", "guide")
        inst = _executor()
        refusal = inst._controlModeGate("computer_click")
        assert refusal is not None
        assert refusal["action_result"]["refusal_code"] == "mode_guide_only"
        assert inst._controlModeGate("computer_screenshot") is None
        cm.resetForTest()
        turn_context.set_turn_identity("", session_id=None)
