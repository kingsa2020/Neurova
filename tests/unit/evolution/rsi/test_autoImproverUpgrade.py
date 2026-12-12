# -*- coding: utf-8 -*-
"""P6-2 改进器自动换版判据：phase≥4 + Γ>0 才入账，低相位不动作。"""

from __future__ import annotations

from unittest.mock import MagicMock

from neurova.evolution.rsi.orchestrator import (
    AUTO_UPGRADE_MIN_GAMMA,
    AUTO_UPGRADE_MIN_PHASE,
    RSIOrchestrator,
)


def _rsi(phase: int) -> RSIOrchestrator:
    rsi = RSIOrchestrator(
        sleep_system=MagicMock(),
        emotion_system=MagicMock(),
        experience_system=MagicMock(),
        tool_memory_system=MagicMock(),
        agent_id="auto-upgrade-agent",
    )
    while rsi.deployment_controller.get_current_phase() < phase:
        rsi.deployment_controller.advance_phase()
    return rsi


def testBelowPhaseDoesNotCallUpgrade(monkeypatch):
    rsi = _rsi(AUTO_UPGRADE_MIN_PHASE - 1)
    called: list = []
    monkeypatch.setattr(
        rsi, "_applyApprovedImproverUpgrade", lambda **kwargs: called.append(kwargs)
    )

    outcome = rsi.autoUpgradeImprover()

    assert outcome["upgraded"] is False
    assert outcome["reason"] == f"phase_below_{AUTO_UPGRADE_MIN_PHASE}"
    assert called == []


def testPhaseFourUsesPositiveGammaGate(monkeypatch):
    rsi = _rsi(AUTO_UPGRADE_MIN_PHASE)
    called: list = []

    def fakeApply(**kwargs):
        called.append(kwargs)
        return {
            "registered": True,
            "version": "I_auto",
            "probe_state": "measured",
            "probe_gamma": 0.2,
            "approved_by": kwargs["approved_by"],
        }

    monkeypatch.setattr(rsi, "_applyApprovedImproverUpgrade", fakeApply)

    outcome = rsi.autoUpgradeImprover()

    assert outcome["upgraded"] is True
    assert outcome["version"] == "I_auto"
    assert called == [
        {"approved_by": f"auto:rsi:phase{AUTO_UPGRADE_MIN_PHASE}",
         "min_gamma": AUTO_UPGRADE_MIN_GAMMA}
    ]
    assert rsi.get_status()["auto_improver_upgrade"]["upgraded"] is True


def testUpgradeRejectionIsHonest(monkeypatch):
    rsi = _rsi(AUTO_UPGRADE_MIN_PHASE)

    def fakeApply(**kwargs):
        raise ValueError("自动换版要求配对探针 measured 且 Γ > 0.0")

    monkeypatch.setattr(rsi, "_applyApprovedImproverUpgrade", fakeApply)

    outcome = rsi.autoUpgradeImprover()

    assert outcome["upgraded"] is False
    assert "Γ" in outcome["reason"]


def testUnavailablePhaseIsFailSoftAndDoesNotAct(monkeypatch):
    """相位读不出来（Mock/字符串）不得把迭代炸掉：不动作并点名原因。"""
    rsi = object.__new__(RSIOrchestrator)
    rsi.deployment_controller = MagicMock()
    rsi.deployment_controller.get_current_phase = lambda: "unknown"
    called: list = []
    monkeypatch.setattr(
        rsi, "_applyApprovedImproverUpgrade", lambda **kwargs: called.append(kwargs)
    )

    outcome = rsi.autoUpgradeImprover()

    assert outcome["upgraded"] is False
    assert outcome["reason"] == "phase_unavailable"
    assert called == []
