# -*- coding: utf-8 -*-
"""S1 进程内 SignalBus（P5-1 完整形态，默认关闭）。

env ``NEUROVA_SIGNAL_BUS_ENABLED=1`` 时启用；高严重度信号跨迭代入队，下一次
RSI 迭代启动时 drain 并并入 feedback_signals。去重 TTL/有界队列/小时配额/
维护窗口只入队不投递；所有丢弃均有计数，不静默。
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

__all__ = ["SignalBus", "SignalEvent", "get_shared_signal_bus", "signalBusEnabled"]

ENABLED_ENV = "NEUROVA_SIGNAL_BUS_ENABLED"
TTL_ENV = "NEUROVA_SIGNAL_BUS_TTL_SECONDS"
MAX_QUEUE_ENV = "NEUROVA_SIGNAL_BUS_MAX_QUEUE"
HOURLY_QUOTA_ENV = "NEUROVA_SIGNAL_BUS_HOURLY_QUOTA"


def _envInt(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def signalBusEnabled() -> bool:
    return (os.environ.get(ENABLED_ENV) or "").strip().lower() in ("1", "true", "on")


@dataclass
class SignalEvent:
    kind: str
    severity: str
    dedupeKey: str
    payload: Dict[str, Any] = field(default_factory=dict)
    tenantId: str = ""
    createdAt: float = field(default_factory=time.time)


class SignalBus:
    """有界、去重、配额的进程内总线；维护窗口内只入队，消费方自行判断。"""

    def __init__(self, maxQueue: int = 100, ttlSeconds: float = 300.0,
                 hourlyQuota: int = 50):
        self._queue: Deque[SignalEvent] = deque(maxlen=max(1, int(maxQueue)))
        self._ttl = max(0.0, float(ttlSeconds))
        self._quota = max(0, int(hourlyQuota))
        self._seen: Dict[str, float] = {}
        self._hourStart = time.monotonic()
        self._hourCount = 0
        self._lock = threading.RLock()
        self._stats = {"published": 0, "deduped": 0, "quotaRejected": 0,
                       "queueDropped": 0, "drained": 0}

    def publish(self, event: SignalEvent) -> bool:
        with self._lock:
            now = time.monotonic()
            if now - self._hourStart >= 3600:
                self._hourStart, self._hourCount = now, 0
            last = self._seen.get(event.dedupeKey)
            if last is not None and now - last < self._ttl:
                self._stats["deduped"] += 1
                return False
            if self._quota and self._hourCount >= self._quota:
                self._stats["quotaRejected"] += 1
                return False
            if len(self._queue) == self._queue.maxlen:
                self._stats["queueDropped"] += 1
            self._seen[event.dedupeKey] = now
            self._queue.append(event)
            self._hourCount += 1
            self._stats["published"] += 1
            return True

    def drain(self, limit: int = 100) -> List[SignalEvent]:
        with self._lock:
            items: List[SignalEvent] = []
            while self._queue and len(items) < max(0, int(limit)):
                items.append(self._queue.popleft())
            self._stats["drained"] += len(items)
            return items

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {**self._stats, "queued": len(self._queue),
                    "hourCount": self._hourCount}


_BUSES: Dict[str, SignalBus] = {}
_BUS_LOCK = threading.RLock()


def get_shared_signal_bus() -> SignalBus:
    key = "|".join((os.environ.get(TTL_ENV) or "",
                    os.environ.get(MAX_QUEUE_ENV) or "",
                    os.environ.get(HOURLY_QUOTA_ENV) or ""))
    with _BUS_LOCK:
        bus = _BUSES.get(key)
        if bus is None:
            bus = SignalBus(
                maxQueue=_envInt(MAX_QUEUE_ENV, 100),
                ttlSeconds=_envInt(TTL_ENV, 300),
                hourlyQuota=_envInt(HOURLY_QUOTA_ENV, 50),
            )
            _BUSES[key] = bus
        return bus


def reset_shared_signal_bus() -> None:
    with _BUS_LOCK:
        _BUSES.clear()
