# -*- coding: utf-8 -*-
"""S1 SignalBus 判据：去重/有界/配额/drain。"""

from __future__ import annotations

from neurova.evolution.harnessn.signal_bus import SignalBus, SignalEvent


def _event(key: str, **payload) -> SignalEvent:
    return SignalEvent(
        kind="feedback_high", severity="high", dedupeKey=key, payload=payload
    )


def testDedupeWithinTtl():
    bus = SignalBus(ttlSeconds=300)
    assert bus.publish(_event("a")) is True
    assert bus.publish(_event("a")) is False
    assert bus.stats()["deduped"] == 1
    assert len(bus.drain()) == 1


def testQueueBoundedDropsOldest():
    bus = SignalBus(maxQueue=2, ttlSeconds=0)
    for index in range(3):
        bus.publish(_event(str(index)))
    assert bus.stats()["queued"] == 2
    assert bus.stats()["queueDropped"] == 1
    drained = bus.drain()
    assert [event.dedupeKey for event in drained] == ["1", "2"]


def testHourlyQuota():
    bus = SignalBus(hourlyQuota=1, ttlSeconds=0)
    assert bus.publish(_event("a")) is True
    assert bus.publish(_event("b")) is False
    assert bus.stats()["quotaRejected"] == 1


def testDrainLimitAndStats():
    bus = SignalBus(ttlSeconds=0)
    for index in range(3):
        bus.publish(_event(str(index)))
    assert len(bus.drain(limit=2)) == 2
    assert bus.stats()["drained"] == 2
    assert bus.stats()["queued"] == 1


def testRollbackSignalConsumedAsIncident(monkeypatch):
    from types import SimpleNamespace

    from neurova.evolution.rsi.generation_orchestrator import GenerationOrchestrator
    from neurova.evolution.rsi.orchestrator import RSIOrchestrator

    monkeypatch.setenv("NEUROVA_SIGNAL_BUS_ENABLED", "1")
    from neurova.evolution.harnessn.signal_bus import reset_shared_signal_bus

    reset_shared_signal_bus()
    publisher = object.__new__(GenerationOrchestrator)
    publisher._publishRollbackSignal(
        SimpleNamespace(generationNo=7), "金丝雀越界"
    )

    consumer = object.__new__(RSIOrchestrator)
    consumer._signalIncidents = []
    feedback = {}
    consumer._drainSignalBusInto(feedback)

    assert feedback == {}
    assert consumer._signalIncidents[0]["kind"] == "g2_regression_cluster"
    assert consumer._signalIncidents[0]["payload"]["generationNo"] == 7
    reset_shared_signal_bus()


def testErrorReflectionPublishedAndConsumed(monkeypatch):
    from types import SimpleNamespace

    from neurova.evolution.rsi.orchestrator import RSIOrchestrator

    monkeypatch.setenv("NEUROVA_SIGNAL_BUS_ENABLED", "1")
    from neurova.evolution.harnessn.signal_bus import reset_shared_signal_bus

    reset_shared_signal_bus()

    class _Growth:
        def read_logs(self, *, type=None, status=None, limit=50):
            return [SimpleNamespace(id="e1", title="错误反思", content="失败原因")]

    rsi = object.__new__(RSIOrchestrator)
    rsi.growth_log_manager = _Growth()
    rsi._signalIncidents = []
    rsi._publishErrorReflections()

    feedback = {}
    rsi._drainSignalBusInto(feedback)
    assert feedback == {}
    assert rsi._signalIncidents[0]["kind"] == "error_reflection"
    assert rsi._signalIncidents[0]["payload"]["reflection_id"] == "e1"
    reset_shared_signal_bus()


def testHumanTakeoverConsumedAsIncident(monkeypatch):
    from neurova.evolution.rsi.orchestrator import RSIOrchestrator

    monkeypatch.setenv("NEUROVA_SIGNAL_BUS_ENABLED", "1")
    from neurova.evolution.harnessn.signal_bus import (
        SignalEvent,
        get_shared_signal_bus,
        reset_shared_signal_bus,
    )

    reset_shared_signal_bus()
    get_shared_signal_bus().publish(
        SignalEvent(
            kind="human_takeover",
            severity="high",
            dedupeKey="human_takeover:s1",
            payload={"system": "human_takeover", "session_id": "s1"},
        )
    )
    consumer = object.__new__(RSIOrchestrator)
    consumer._signalIncidents = []
    feedback = {}
    consumer._drainSignalBusInto(feedback)
    assert feedback == {}
    assert consumer._signalIncidents[0]["kind"] == "human_takeover"
    reset_shared_signal_bus()
