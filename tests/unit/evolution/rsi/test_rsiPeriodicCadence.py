# -*- coding: utf-8 -*-
"""P5-2 periodic 兜底 + 维护窗口判据。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from neurova.evolution.harnessn.cadence import (
    inMaintenanceWindow,
    periodicIntervalSeconds,
)
from neurova.evolution.rsi.agent_wiring import wirePeriodicRsi


def testPeriodicIntervalDefaultsOff(monkeypatch):
    monkeypatch.delenv("NEUROVA_RSI_PERIODIC_SECONDS", raising=False)
    assert periodicIntervalSeconds() == 0
    monkeypatch.setenv("NEUROVA_RSI_PERIODIC_SECONDS", "30")
    assert periodicIntervalSeconds() == 0
    monkeypatch.setenv("NEUROVA_RSI_PERIODIC_SECONDS", "120")
    assert periodicIntervalSeconds() == 120


def testMaintenanceWindowIncludingOvernight():
    assert inMaintenanceWindow(datetime(2026, 12, 12, 10, 0), "") is True
    assert inMaintenanceWindow(datetime(2026, 12, 12, 10, 0), "09:00-11:00") is True
    assert inMaintenanceWindow(datetime(2026, 12, 12, 12, 0), "09:00-11:00") is False
    assert inMaintenanceWindow(datetime(2026, 12, 12, 23, 30), "23:00-02:00") is True
    assert inMaintenanceWindow(datetime(2026, 12, 12, 1, 30), "23:00-02:00") is True
    assert inMaintenanceWindow(datetime(2026, 12, 12, 12, 0), "23:00-02:00") is False
    assert inMaintenanceWindow(datetime(2026, 12, 12, 12, 0), "bad") is True


def testWirePeriodicRsiRegistersAndTicks(monkeypatch):
    monkeypatch.setenv("NEUROVA_RSI_PERIODIC_SECONDS", "120")
    monkeypatch.delenv("NEUROVA_RSI_MAINTENANCE_WINDOW", raising=False)
    jobs: list = []
    calls: list = []

    class _Scheduler:
        def addSystemJob(self, func, jobId, seconds):
            jobs.append((func, jobId, seconds))

    orchestrator = SimpleNamespace(run_iteration=lambda: calls.append(True))

    interval = wirePeriodicRsi(orchestrator, agentId="a1", scheduler=_Scheduler())

    assert interval == 120
    assert jobs[0][1] == "rsi_periodic_a1" and jobs[0][2] == 120
    jobs[0][0]()  # 窗口未配置 → 执行一 tick
    assert calls == [True]


def testWirePeriodicRsiSkipsWhenDisabled(monkeypatch):
    monkeypatch.delenv("NEUROVA_RSI_PERIODIC_SECONDS", raising=False)
    jobs: list = []

    class _Scheduler:
        def addSystemJob(self, *args):
            jobs.append(args)

    assert wirePeriodicRsi(object(), agentId="a1", scheduler=_Scheduler()) == 0
    assert jobs == []
