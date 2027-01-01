# -*- coding: utf-8 -*-
"""AS-6 向导/只观察模式（guide）红灯契约：只允许观察/标注，一切变更动作拒绝。"""
from __future__ import annotations

import pytest

from neurova.computer_use import action_result as ar
from neurova.computer_use import control_mode as cm


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    cm.resetForTest()
    monkeypatch.setattr(
        "neurova.core.app_settings.get_advanced_settings",
        lambda: {"desktop_control_mode": "operate", "desktop_control_mode_channels": {}},
    )
    yield
    cm.resetForTest()


class TestGuideMode:
    def testGuideRegisteredInVocabulary(self):
        assert cm.MODE_GUIDE == "guide"
        assert "guide" in cm.MODES
        assert "mode_guide_only" in ar.REFUSAL_CODES
        assert ar.REFUSAL_RETRY_ADVICE["mode_guide_only"] == "never"

    def testGuideAllowsObservationAndAnnotation(self, monkeypatch):
        cm.resetForTest()
        cm.setMode("t1", "s1", "guide")
        for tool in ("computer_screenshot", "computer_dom_snapshot", "computer_point_at",
                     "computer_verify", "computer_wait"):
            assert cm.gateTool("t1", "s1", tool) is None, tool

    def testGuideRejectsAllMutations(self, monkeypatch):
        cm.resetForTest()
        cm.setMode("t1", "s1", "guide")
        for tool in ("computer_click", "computer_type", "computer_shell",
                     "computer_ssh_exec", "device_open_url", "computer_fast"):
            refusal = cm.gateTool("t1", "s1", tool)
            assert refusal and refusal["code"] == "mode_guide_only", tool

    def testGuideLeaseExpiresToViewNotOperate(self):
        cm._setClockForTest(lambda: 0.0)
        status = cm.setMode("t1", "s1", "guide", ttlSeconds=10)
        assert status["mode"] == "guide"
        assert status["fallback"] == "view"
        cm._setClockForTest(lambda: 11.0)
        refusal = cm.gateTool("t1", "s1", "computer_click")
        assert refusal and refusal["code"] in ("mode_view_only", "mode_guide_only")
        assert cm.status("t1", "s1")["mode"] == "view"

    def testDefaultCanBeGuideViaAppSettings(self, monkeypatch):
        monkeypatch.setattr(
            "neurova.core.app_settings.get_advanced_settings",
            lambda: {"desktop_control_mode": "guide", "desktop_control_mode_channels": {}},
        )
        cm.resetForTest()
        assert cm.status("t1", "s1")["mode"] == "guide"
        refusal = cm.gateTool("t1", "s1", "computer_click")
        assert refusal and refusal["code"] == "mode_guide_only"
