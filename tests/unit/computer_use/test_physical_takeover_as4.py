# -*- coding: utf-8 -*-
"""AS-4 物理输入即时接管红灯契约：暂停 cause/handoff、释放按住输入、快批停步。"""
from __future__ import annotations

from neurova.computer_use import desktop_pause
from neurova.computer_use import physical_takeover as pt


class TestPhysicalTakeoverState:
    def setup_method(self):
        desktop_pause.resetForTest()
        pt.resetForTest()

    def teardown_method(self):
        desktop_pause.resetForTest()
        pt.resetForTest()

    def testTriggerPausesWithHandoffMetadata(self, monkeypatch):
        released = []
        monkeypatch.setattr(pt, "releaseHeldSyntheticInputs", lambda: released.append(True))
        out = pt.triggerTakeover(tenantId="t1", sessionKey="s1", source="physical")
        assert out and out["paused"] is True
        assert released == [True]
        assert pt.takeoverRequested() is True
        detail = desktop_pause.pausedDetail("t1", "s1")
        assert detail["cause"] == "physical_takeover"
        assert detail["handoff_ready"] is True
        assert detail["local_resume_required"] is True
        assert desktop_pause.pausedCause("t1", "s1") == "physical_takeover"

    def testLocalResumeClearsHandoff(self, monkeypatch):
        monkeypatch.setattr(pt, "releaseHeldSyntheticInputs", lambda: None)
        pt.triggerTakeover(tenantId="t1", sessionKey="s2")
        assert desktop_pause.resumeSession("t1", "s2") is True
        assert desktop_pause.pausedDetail("t1", "s2") is None
        pt.resetTakeoverForTest()
        assert pt.takeoverRequested() is False

    def testTriggerIsIdempotentAndDoesNotReleaseTwice(self, monkeypatch):
        released = []
        monkeypatch.setattr(pt, "releaseHeldSyntheticInputs", lambda: released.append(True))
        pt.triggerTakeover(tenantId="t1", sessionKey="s3")
        pt.triggerTakeover(tenantId="t1", sessionKey="s3")
        assert len(released) == 1

    def testTriggerAgainAllowedAfterLocalResume(self, monkeypatch):
        released = []
        monkeypatch.setattr(pt, "releaseHeldSyntheticInputs", lambda: released.append(True))
        pt.triggerTakeover(tenantId="t1", sessionKey="s4")
        desktop_pause.resumeSession("t1", "s4")
        out = pt.triggerTakeover(tenantId="t1", sessionKey="s4")
        assert out["paused"] is True
        assert len(released) == 2
        assert desktop_pause.pausedDetail("t1", "s4")["cause"] == "physical_takeover"

    def testDetectionIgnoresSyntheticQuietWindow(self, monkeypatch):
        monkeypatch.setattr(pt, "syntheticInputQuietWindowS", lambda: 0.2)
        assert pt.detectInputTransition(
            0.5, 0.01, lastSyntheticAge=0.05, monitorAge=0.3,
            quietWindowS=0.2,
        ) is False
        assert pt.detectInputTransition(
            0.5, 0.01, lastSyntheticAge=0.6, monitorAge=0.7,
            quietWindowS=0.2,
        ) is True

    def testMonitorActionStartsAndStopsWithoutWatcherInTest(self):
        with pt.monitorAction("t1", "s9", startWatcher=False) as activated:
            assert activated is True
            assert pt.activeMonitor()["session_key"] == "s9"
        assert pt.activeMonitor() is None


class TestTakeoverWiring:
    def testDesktopPauseGateUsesPhysicalTakeoverCode(self, monkeypatch):
        from neurova.tool_executor import ToolExecutor

        desktop_pause.resetForTest()
        pt.resetForTest()
        monkeypatch.setattr(pt, "releaseHeldSyntheticInputs", lambda: None)
        pt.triggerTakeover(tenantId="t1", sessionKey="s1")
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        monkeypatch.setattr(
            "neurova.core.turn_context.get_turn_session_id", lambda: "s1"
        )
        inst = ToolExecutor.__new__(ToolExecutor)
        out = inst._desktopPauseGate("computer_click")
        assert out is not None
        assert out["action_result"]["refusal_code"] == "physical_takeover"

    def testPreStepStopReturnsPhysicalTakeover(self, monkeypatch):
        from neurova.computer_use import step_executor as se
        from neurova.core import cancel_token
        from neurova.computer_use import delivery_policy

        desktop_pause.resetForTest()
        pt.resetForTest()
        monkeypatch.setattr(pt, "releaseHeldSyntheticInputs", lambda: None)
        pt.triggerTakeover(tenantId="t1", sessionKey="s1")
        monkeypatch.setattr(cancel_token, "getTurnCancelToken", lambda: None)
        monkeypatch.setattr(
            delivery_policy, "checkForegroundForTarget",
            lambda *a, **k: {"allowed": True},
        )
        assert se._preStepStop("t1", "s1", None) == "physical_takeover"


class TestReleaseHeldInputs:
    def testReleaseCallsKeyUpAndMouseUpViaPyAutoGUI(self, monkeypatch):
        calls = []

        class FakeGui:
            def keyUp(self, key):
                calls.append(("keyUp", key))

            def mouseUp(self, button="left"):
                calls.append(("mouseUp", button))

        monkeypatch.setattr(
            "neurova.computer_use.input_pacing.loadPyAutoGUI", lambda: FakeGui()
        )
        pt.releaseHeldSyntheticInputs()
        assert ("mouseUp", "left") in calls
        assert ("mouseUp", "right") in calls
        assert ("mouseUp", "middle") in calls
        assert any(kind == "keyUp" and key in ("shift", "ctrl", "alt") for kind, key in calls)
