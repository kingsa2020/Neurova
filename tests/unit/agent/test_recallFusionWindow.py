# -*- coding: utf-8 -*-
"""S4 滚动窗口：3×100 错误率 + p95 延迟熔断判据。"""
from __future__ import annotations

from neurova.agent.recall_coordinate import FusionWindow


def testErrorRateTripsAfterThreeWindows():
    window = FusionWindow()
    for index in range(300):
        window.record(index % 50 != 0, 1.0)

    assert window.shouldTrip() is True
    assert window.readout()["errorRate"] == 0.02


def testHealthyWindowDoesNotTrip():
    window = FusionWindow()
    for _ in range(300):
        window.record(True, 5.0)

    assert window.shouldTrip() is False
    assert window.readout()["tripped"] is False


def testP95TripsOnSlowWindow():
    window = FusionWindow()
    for _ in range(300):
        window.record(True, 60.0)

    assert window.shouldTrip() is True


def testIncompleteWindowDoesNotTrip():
    window = FusionWindow()
    for _ in range(299):
        window.record(False, 1.0)

    assert window.shouldTrip() is False


def testPairedP95TripsWhenFusionSlowerThanTwiceLegacy():
    window = FusionWindow()
    for _ in range(100):
        window.recordPair(10.0, 1.0)

    assert window.shouldTrip() is True
    assert window.readout()["pairedRatio"] == 10.0


def testPairedHealthyRatioDoesNotTrip():
    window = FusionWindow()
    for _ in range(100):
        window.recordPair(5.0, 5.0)

    assert window.shouldTrip() is False
    assert window.readout()["pairedRatio"] == 1.0


def testPairedIncompleteDoesNotTrip():
    window = FusionWindow()
    for _ in range(99):
        window.recordPair(10.0, 1.0)

    assert window.shouldTrip() is False
