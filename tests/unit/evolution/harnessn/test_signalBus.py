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
