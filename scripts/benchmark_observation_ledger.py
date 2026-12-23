# -*- coding: utf-8 -*-
"""M1 召回观察台账生产 CLI（E-16）。

把 `benchmark/observation_ledger` + `recall_observation_gate` + `recall_observation_runner`
接到生产命令行入口（此前仅 tests/manual 可达）：

    python scripts/benchmark_observation_ledger.py gate   <ledger.jsonl>
    python scripts/benchmark_observation_ledger.py inject <ledger.jsonl> --start 2026-01-01T00:00:00+00:00
    python scripts/benchmark_observation_ledger.py replay <ledger.jsonl> --dates 2026-11-30T08:00:00+00:00 ...

记录一律如实带 simulated 标记；simulated 记录不满足生产 eligible 门禁。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _print(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="M1 recall observation ledger CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    pGate = sub.add_parser("gate", help="读取台账并输出门禁判定")
    pGate.add_argument("ledger")

    pInject = sub.add_parser("inject", help="注入模拟观察窗口（simulated=true）")
    pInject.add_argument("ledger")
    pInject.add_argument("--start", required=True)

    pReplay = sub.add_parser("replay", help="按逻辑日期重放观察批次")
    pReplay.add_argument("ledger")
    pReplay.add_argument("--dates", nargs="+", required=True)

    args = parser.parse_args(argv)
    if args.command == "gate":
        from neurova.benchmark.observation_ledger import observationGateFromLedger

        _print(observationGateFromLedger(args.ledger))
        return 0
    if args.command == "inject":
        from neurova.benchmark.observation_ledger import injectObservationWindow

        _print(injectObservationWindow(args.ledger, start=args.start))
        return 0
    from neurova.benchmark.recall_observation_runner import runReplayObservationSpan

    _print(runReplayObservationSpan(
        args.ledger,
        dates=args.dates,
        provider=lambda _date: {"hit5": 0.80, "mrr": 0.6789, "trapDelta": 0, "queryCount": 30},
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
