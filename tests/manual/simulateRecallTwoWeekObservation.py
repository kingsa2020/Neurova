# -*- coding: utf-8 -*-
"""模拟 M1 两周观察：15 个逻辑日批次，全部 simulated/replay，供人工审核。"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.observation_ledger import (  # noqa: E402
    appendObservation,
    loadObservations,
    observationGateFromLedger,
)


def main() -> int:
    path = ROOT / "data" / "benchmark" / "recall_two_week_observations.jsonl"
    start = date(2026, 11, 30)
    existing = {
        str(row.get("batchId") or "") for row in loadObservations(path)
    }
    inserted = 0
    for offset in range(15):
        day = start + timedelta(days=offset)
        batchId = "two-week-%s" % day.isoformat()
        if batchId in existing:
            continue
        appendObservation(path, {
            "batchId": batchId,
            "observedAt": "%sT08:00:00+00:00" % day.isoformat(),
            "hit5": 0.80,
            "mrr": 0.6789,
            "trapDelta": 0,
            "queryCount": 30,
            "simulated": True,
            "replay": True,
            "source": "two-week-simulation",
        })
        inserted += 1
    gate = observationGateFromLedger(path)
    print("path=%s inserted=%s gate=%s" % (path, inserted, gate))
    assert gate["eligible"] is False
    assert gate["simulatedEligible"] is True
    assert gate["observedDays"] == 14
    assert gate["simulatedCount"] >= 3
    assert gate["minQueryCount"] == 30
    assert "simulated" in gate["basis"].lower()
    print("PASS: M1 模拟两周观察（15 批/14 天，simulated；不能通过生产门禁）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
