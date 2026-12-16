# -*- coding: utf-8 -*-
"""向开发数据根注入两周模拟观察数据（3 批，间隔 7 天）。

默认写 `data/benchmark/recall_observations.jsonl`；所有记录 `simulated=true`，
只用于验证门禁逻辑，不构成生产观察期、不翻默认、不退役 S7。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.observation_ledger import (  # noqa: E402
    injectObservationWindow,
    observationGateFromLedger,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--path",
        default=str(ROOT / "data" / "benchmark" / "recall_observations.jsonl"),
    )
    parser.add_argument("--start", default="2026-11-30T00:00:00+00:00")
    parser.add_argument("--spacing-days", type=int, default=7)
    parser.add_argument("--batches", type=int, default=3)
    args = parser.parse_args()

    inserted = injectObservationWindow(
        args.path, start=args.start,
        batches=args.batches, spacingDays=args.spacing_days,
    )
    gate = observationGateFromLedger(args.path)
    print(f"inserted={len(inserted)} path={args.path}")
    print(f"gate={gate}")
    assert gate["eligible"] is False
    assert gate["simulated"] is True
    assert gate["simulatedEligible"] is True
    assert gate["minQueryCount"] == 30
    assert "simulated" in gate["basis"].lower()
    print("PASS: 两周模拟观察数据已注入（simulated；不构成生产观察期，不翻默认）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
