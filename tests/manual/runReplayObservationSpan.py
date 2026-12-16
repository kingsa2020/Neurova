# -*- coding: utf-8 -*-
"""M1 逻辑两周自动观察：三个 replay 日期跑批次、写台账，simulated 不能过生产门禁。

日期是逻辑填充（simulated/replay），不等待真实时间、不需要人工；
不翻默认、不退役 S7。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.recall_observation_runner import runReplayObservationSpan  # noqa: E402

DATES = (
    "2026-11-30T08:00:00+00:00",
    "2026-12-07T08:00:00+00:00",
    "2026-12-14T08:00:00+00:00",
)


def _provider(_date: str):
    # A/B on 档实测读数（fixture 固定值；真实 provider 可替换为跑管线）。
    return {
        "hit5": 0.80, "mrr": 0.6789, "trapDelta": 0, "queryCount": 30,
    }


def main() -> int:
    path = ROOT / "data" / "benchmark" / "recall_replay_observations.jsonl"
    result = runReplayObservationSpan(path, dates=DATES, provider=_provider)
    print(f"inserted={len(result['records'])} path={path}")
    print(f"gate={result['gate']}")
    assert result["gate"]["eligible"] is False
    assert result["gate"]["simulatedEligible"] is True
    assert result["gate"]["observedDays"] == 14
    assert result["gate"]["simulatedCount"] >= 3
    assert result["gate"]["minQueryCount"] == 30
    assert "simulated" in result["gate"]["basis"].lower()
    print("PASS: M1 逻辑两周自动观察（replay 3 批×14 天；simulated 不能过生产门禁；未翻默认/S7）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
