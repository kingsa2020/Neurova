# -*- coding: utf-8 -*-
"""M1 观察期门禁模拟：用回溯日期填三批 A/B 记录，验证门禁逻辑。

**日期是模拟填充**，不构成生产观察期；本脚本不翻默认、不退役 S7。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.recall_observation_gate import evaluateObservationGate  # noqa: E402

SIMULATED = [
    {"observedAt": "2026-11-30T00:00:00+00:00", "hit5": 0.80,
     "mrr": 0.6789, "trapDelta": 0, "queryCount": 30, "simulated": True},
    {"observedAt": "2026-12-07T00:00:00+00:00", "hit5": 0.80,
     "mrr": 0.6789, "trapDelta": 0, "queryCount": 30, "simulated": True},
    {"observedAt": "2026-12-14T00:00:00+00:00", "hit5": 0.80,
     "mrr": 0.6789, "trapDelta": 0, "queryCount": 30, "simulated": True},
]


def main() -> int:
    gate = evaluateObservationGate(SIMULATED)
    print(f"simulatedGate={gate}")
    assert gate["eligible"] is False
    assert gate["simulatedEligible"] is True
    assert gate["batches"] == 3
    assert gate["observedDays"] == 14
    assert gate["minQueryCount"] == 30
    assert gate["simulated"] is True and gate["simulatedCount"] == 3
    assert "simulated" in gate["basis"].lower()

    sameDay = [dict(item, observedAt="2026-12-14T00:00:00+00:00") for item in SIMULATED]
    blocked = evaluateObservationGate(sameDay)
    print(f"sameDayGate={blocked}")
    assert blocked["eligible"] is False
    assert blocked["observedDays"] == 0
    print("PASS: M1 观察期门禁模拟（模拟三批×14 天被挡，不构成生产观察期；同日三批被挡）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
