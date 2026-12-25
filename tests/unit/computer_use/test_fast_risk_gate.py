# -*- coding: utf-8 -*-
"""A3 · 快模风险门（五类显式信号窄口径、纯函数、亚毫秒）+ 目标窗口在场让位。"""
from __future__ import annotations

import time

import pytest

from neurova.computer_use import delivery_policy
from neurova.computer_use import fast_batch as fb
from neurova.computer_use import fast_risk as fr


def _plan(anchor, followups=None, frame_id=None):
    payload = {"anchor": anchor, "followups": followups or []}
    if frame_id:
        payload["frame_id"] = frame_id
    return fb.validateFastPlan(
        payload,
        frame_id_checker=lambda sessionKey, frameId: (True, ""),
        sessionKey="s1",
        maxFollowups=7,
    )


class TestExplicitSignalsOnly:
    def test_commonLowRiskOpsDoNotTrigger(self):
        assert fr.assessPlan(_plan({"action": "type", "text": "Hello world"})).risky is False
        assert fr.assessPlan(_plan({"action": "type", "text": "Quarterly report title"})).risky is False
        assert fr.assessPlan(_plan({"action": "key", "key": "enter"})).risky is False
        assert fr.assessPlan(_plan({"action": "scroll", "scroll_y": -3})).risky is False
        assert fr.assessPlan(_plan({"action": "click", "x": 10, "y": 20}, frame_id="f-1")).risky is False

    @pytest.mark.parametrize(
        "action,signal",
        [
            ({"action": "type", "text": "send message"}, "send"),
            ({"action": "paste", "text": "发送给张三"}, "send"),
            ({"action": "type", "text": "delete all files"}, "delete"),
            ({"action": "set_value", "value": "清空记录", "index": 1}, "delete"),
            ({"action": "type", "text": "pay 100 dollars"}, "pay"),
            ({"action": "type", "text": "确认支付"}, "pay"),
            ({"action": "type", "text": "my password is xyz"}, "credential"),
            ({"action": "set_value", "value": "登录密码", "index": 1}, "credential"),
            ({"action": "key", "key": "alt+f4"}, "destructive_key"),
            ({"action": "key", "key": "shift+delete"}, "destructive_key"),
        ],
    )
    def test_eachSignalTriggersRisk(self, action, signal):
        plan = _plan(action)
        risk = fr.assessPlan(plan)
        assert risk.risky is True
        assert signal in risk.signals, (action, risk)
        assert risk.irreversible is True

    def test_unknownTargetDoesNotAskAutomatically(self):
        risk = fr.assessPlan(_plan({"action": "click", "x": 1, "y": 2}, frame_id="f-1"))
        assert risk.risky is False and risk.signals == ()

    def test_modelEffectCanOnlyRaiseRisk(self):
        low = _plan({"action": "type", "text": "hello"})
        raised = fr.assessPlan(low, modelEffect={"risky": True})
        assert raised.risky is True
        risky = _plan({"action": "type", "text": "delete all"})
        lowered = fr.assessPlan(risky, modelEffect={"risky": False})
        assert lowered.risky is True, "模型 effect 只能升风险，不得降"

    def test_gateEnvOffDisablesRiskSignals(self, monkeypatch):
        monkeypatch.setenv(fr.RISK_GATE_ENV, "off")
        risk = fr.assessPlan(_plan({"action": "type", "text": "delete all"}))
        assert risk.risky is False
        assert fr.riskGateEnabled() is False

    def test_singleAssessmentIsSubMillisecond(self):
        plan = _plan({"action": "type", "text": "send message to team"})
        for _ in range(20):
            fr.assessPlan(plan)
        started = time.perf_counter()
        for _ in range(500):
            fr.assessPlan(plan)
        avg_ms = (time.perf_counter() - started) * 1000 / 500
        assert avg_ms < 1.0, f"单次判定 {avg_ms:.3f}ms 超过亚毫秒口径"


class TestTargetWindowPresence:
    @pytest.fixture(autouse=True)
    def _presence_on(self, monkeypatch):
        # §3.3-6 统一默认 off；目标窗口让位用例显式打开开关
        monkeypatch.setenv(delivery_policy.PRESENCE_ENV, "1")

    def test_targetAppActiveYieldsForUser(self, monkeypatch):
        out = delivery_policy.checkForegroundForTarget(
            "t1", "s1", targetWindowTitle="Notepad",
            idleSeconds=1.0, foregroundTitle="Untitled - Notepad",
        )
        assert out["allowed"] is False
        assert out["code"] == "user_control"

    def test_backgroundAppActivityDoesNotInterrupt(self, monkeypatch):
        out = delivery_policy.checkForegroundForTarget(
            "t1", "s1", targetWindowTitle="Notepad",
            idleSeconds=1.0, foregroundTitle="Chrome",
        )
        assert out["allowed"] is True
        assert out["reason"] == "user_active_background"

    def test_idleAutoRecoversWithoutManualResume(self):
        out = delivery_policy.checkForegroundForTarget(
            "t1", "s1", targetWindowTitle="Notepad",
            idleSeconds=999.0, foregroundTitle="Notepad",
        )
        assert out["allowed"] is True
        assert out["reason"] == "idle"

    def test_unknownTargetOrForegroundDoesNotPause(self):
        out = delivery_policy.checkForegroundForTarget(
            "t1", "s1", targetWindowTitle=None,
            idleSeconds=1.0, foregroundTitle="Notepad",
        )
        assert out["allowed"] is True
        out2 = delivery_policy.checkForegroundForTarget(
            "t1", "s1", targetWindowTitle="Notepad",
            idleSeconds=1.0, foregroundTitle=None,
        )
        assert out2["allowed"] is True

    def test_envOffRollsBackToNoYield(self, monkeypatch):
        monkeypatch.setenv(delivery_policy.PRESENCE_ENV, "off")
        out = delivery_policy.checkForegroundForTarget(
            "t1", "s1", targetWindowTitle="Notepad",
            idleSeconds=1.0, foregroundTitle="Notepad",
        )
        assert out["allowed"] is True
        assert out["reason"] == "presence_disabled"
