# -*- coding: utf-8 -*-
"""M1 replay 观察 runner：按逻辑日期自动跑批次、写台账并过门禁。

不等待真实两周、不需要人工：`dates` 是三个逻辑日期，provider 在该日期跑
A/B（或读取固定读数），记录强制 simulated=true 并记录 queryCount 数据量。
只验证模拟观测/门禁链路，不翻默认；simulated 记录不能通过生产 `eligible`。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Sequence

from neurova.benchmark.observation_ledger import (
    appendObservation,
    loadObservations,
    observationGateFromLedger,
)

REPLAY_SOURCE = "replay-runner"


def runReplayObservationSpan(
    path: Any,
    *,
    dates: Sequence[str],
    provider: Callable[[str], Mapping[str, Any]],
    source: str = REPLAY_SOURCE,
) -> Dict[str, Any]:
    """逐逻辑日期跑一批；batchId 幂等；返回新增记录与门禁读数。"""
    target = Path(path)
    existing = {
        str(row.get("batchId") or "") for row in loadObservations(target)
    }
    records = []
    for date in dates:
        batchId = "replay-%s" % str(date)
        if batchId in existing:
            continue
        metrics = provider(str(date)) or {}
        row = appendObservation(target, {
            "batchId": batchId,
            "observedAt": str(date),
            "hit5": float(metrics.get("hit5") or 0.0),
            "mrr": float(metrics.get("mrr") or 0.0),
            "trapDelta": int(metrics.get("trapDelta") or 0),
            "queryCount": int(metrics.get("queryCount") or 0),
            "simulated": True,
            "replay": True,
            "source": source,
        })
        existing.add(batchId)
        records.append(row)
    return {
        "records": records,
        "gate": observationGateFromLedger(target),
    }
