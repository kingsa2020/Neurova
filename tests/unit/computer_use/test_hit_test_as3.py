# -*- coding: utf-8 -*-
"""AS-3 指针命中预检红灯契约：hit == focus / hit != focus / 几何缺失 / binding 变化。"""
from __future__ import annotations

from neurova.computer_use import hit_test as ht


def _probes(*, hit=100, fg=100, rect=(0, 0, 800, 600), root=lambda h: h):
    return {
        "point": lambda x, y: hit,
        "foreground": lambda: fg,
        "rect": lambda hwnd: rect,
        "root": root,
    }


class TestHitTestPreflight:
    def testDisabledByDefaultDoesNotBlock(self):
        assert ht.preflightPointerAction(
            "computer_click", {"x": 10, "y": 10}, probes=_probes(hit=200, fg=100)
        ) is None

    def testHitEqualsForegroundAllowedWhenEnabled(self):
        out = ht.preflightPointerAction(
            "computer_click", {"x": 10, "y": 10}, probes=_probes(),
            policy={"hit_test": True},
        )
        assert out is None

    def testHitDifferentForegroundRefused(self):
        out = ht.preflightPointerAction(
            "computer_click", {"x": 10, "y": 10}, probes=_probes(hit=200, fg=100),
            policy={"hit_test": True},
        )
        assert out and out["reason"] == "hit_test_mismatch"

    def testPointOutsideExpectedGeometryRefused(self):
        out = ht.preflightPointerAction(
            "computer_click", {"x": 900, "y": 10}, probes=_probes(),
            policy={"hit_test": True},
        )
        assert out and out["reason"] == "hit_test_mismatch"

    def testMissingGeometryFailsClosed(self):
        out = ht.preflightPointerAction(
            "computer_click", {"x": 10, "y": 10},
            probes=_probes(rect=None), policy={"hit_test": True},
        )
        assert out and out["reason"] == "hit_test_unverifiable"

    def testMissingForegroundFailsClosed(self):
        out = ht.preflightPointerAction(
            "computer_click", {"x": 10, "y": 10},
            probes=_probes(fg=None), policy={"hit_test": True},
        )
        assert out and out["reason"] == "hit_test_unverifiable"

    def testDragChecksStartAndEndBindingChange(self):
        points = iter([100, 200])

        def point(x, y):
            return next(points)

        probes = {
            "point": point,
            "foreground": lambda: 100,
            "rect": lambda hwnd: (0, 0, 800, 600),
            "root": lambda h: h,
        }
        out = ht.preflightPointerAction(
            "computer_drag",
            {"start_x": 10, "start_y": 10, "end_x": 200, "end_y": 200},
            probes=probes, policy={"hit_test": True},
        )
        assert out and out["reason"] == "hit_test_mismatch"

    def testDragBothPointsSameForegroundAllowed(self):
        probes = {
            "point": lambda x, y: 100,
            "foreground": lambda: 100,
            "rect": lambda hwnd: (0, 0, 800, 600),
            "root": lambda h: h,
        }
        assert ht.preflightPointerAction(
            "computer_drag",
            {"start_x": 10, "start_y": 10, "end_x": 200, "end_y": 200},
            probes=probes, policy={"hit_test": True},
        ) is None

    def testChildWindowSameRootAccepted(self):
        probes = {
            "point": lambda x, y: 101,
            "foreground": lambda: 100,
            "rect": lambda hwnd: (0, 0, 800, 600),
            "root": lambda h: 100 if h in (100, 101) else h,
        }
        assert ht.preflightPointerAction(
            "computer_click", {"x": 10, "y": 10},
            probes=probes, policy={"hit_test": True},
        ) is None

    def testExplicitWindowTitleMismatchRefused(self):
        probes = {
            "point": lambda x, y: 100,
            "foreground": lambda: 100,
            "rect": lambda hwnd: (0, 0, 800, 600),
            "root": lambda h: h,
            "title": lambda hwnd: "Notepad",
        }
        out = ht.preflightPointerAction(
            "computer_click", {"x": 10, "y": 10, "window_title": "Calculator"},
            probes=probes, policy={"hit_test": True},
        )
        assert out and out["reason"] == "hit_test_mismatch"

    def testNonPointerToolSkips(self):
        assert ht.preflightPointerAction(
            "computer_type", {"text": "x"}, probes=_probes(hit=200, fg=100),
            policy={"hit_test": True},
        ) is None

    def testEnvOverrideEnables(self, monkeypatch):
        monkeypatch.setenv(ht.HIT_TEST_ENV, "1")
        assert ht.hitTestEnabled(policy={}) is True
        monkeypatch.setenv(ht.HIT_TEST_ENV, "off")
        assert ht.hitTestEnabled(policy={"hit_test": True}) is False
