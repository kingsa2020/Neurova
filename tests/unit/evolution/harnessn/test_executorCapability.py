# -*- coding: utf-8 -*-
"""执行体能力画像台账判据（P4-2 前置件）。

钉住：Laplace 存活率（新执行体不冒充 100%）、按分排序、落盘读回、
空 id 不造匿名画像、条目有界。
"""

from __future__ import annotations

from neurova.evolution.harnessn.capability import (
    MAX_EXECUTORS,
    ExecutorCapabilityLedger,
)


def testRecordRankAndReadout(tmp_path):
    ledger = ExecutorCapabilityLedger(tmp_path / "capability.json")
    for _ in range(3):
        ledger.recordOutcome("agent-good", survived=True)
    ledger.recordOutcome("agent-bad", survived=False)

    assert ledger.score("agent-good") > ledger.score("agent-bad")
    assert ledger.rank(["agent-bad", "agent-good"]) == ["agent-good", "agent-bad"]
    readout = ledger.readout()
    assert readout[0]["executor_id"] == "agent-good"
    assert readout[0]["attempts"] == 3
    assert readout[0]["survived"] == 3
    assert {item["executor_id"] for item in readout} == {"agent-good", "agent-bad"}


def testPersistenceAcrossInstances(tmp_path):
    path = tmp_path / "capability.json"
    first = ExecutorCapabilityLedger(path)
    first.recordOutcome("agent-x", survived=True, source="external")
    first.recordOutcome("agent-x", survived=False, source="external")

    second = ExecutorCapabilityLedger(path)
    readout = second.readout()
    assert readout[0]["executor_id"] == "agent-x"
    assert readout[0]["attempts"] == 2
    assert readout[0]["survived"] == 1
    assert readout[0]["sources"] == {"external": 2}


def testEmptyExecutorIgnoredAndBounded(tmp_path):
    ledger = ExecutorCapabilityLedger(tmp_path / "capability.json")
    assert ledger.recordOutcome("", survived=True) is None
    for index in range(MAX_EXECUTORS + 5):
        ledger.recordOutcome(f"agent-{index}", survived=bool(index % 2))
    assert len(ledger.readout(limit=MAX_EXECUTORS + 10)) <= MAX_EXECUTORS
