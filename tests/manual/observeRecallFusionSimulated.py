# -*- coding: utf-8 -*-
"""V3 模拟观察：用真实配对 A/B 在模拟时间跨度上跑 3 批 × 30 查询。

逻辑日期 2026-11-30 / 12-07 / 12-14（跨度 14 天），每批真跑一次
`liveVerify_recallFusionAB` 的配对捕获与 on/off 指标；记录强制
simulated=true / replay=true，数据量 queryCount=30，不冒充生产观察期。
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.observation_ledger import (  # noqa: E402
    loadObservations,
    observationGateFromLedger,
)
from neurova.benchmark.recall_observation_runner import (  # noqa: E402
    runReplayObservationSpan,
)
from neurova.benchmark.recall_quality import (  # noqa: E402
    build_seeded_manager,
    make_engine,
    warmup_engine,
)
from neurova.cognitive_layers.memory_layer.neurova_recall import (  # noqa: E402
    NeurovaRecallEngine,
)
from tests.manual.liveVerify_recallFusionAB import _capture, _metrics  # noqa: E402

DATES = (
    "2026-11-30T08:00:00+00:00",
    "2026-12-07T08:00:00+00:00",
    "2026-12-14T08:00:00+00:00",
)
PATH = ROOT / "data" / "benchmark" / "recall_ab_observations.jsonl"


def _measureBatch(date: str) -> dict:
    clockAt = datetime.fromisoformat(date.replace("Z", "+00:00"))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        manager, roleToId, queries = build_seeded_manager(
            str(Path(tmp) / "ab.db"), "C", fixed_ids=True, now_override=clockAt,
        )
        manager._hit_writeback = False
        clock = lambda: clockAt  # noqa: E731
        recallLegacy = make_engine(manager, clock=clock)
        recallRrf = NeurovaRecallEngine(
            memory_manager=manager,
            use_plugins=False,
            clock=clock,
            fusion_mode="rrf",
        )
        warmup_engine(recallLegacy, queries, roleToId)
        warmup_engine(recallRrf, queries, roleToId)
        captured = asyncio.run(_capture(recallLegacy, recallRrf, queries))
        off = _metrics(captured, roleToId, "off")
        on = _metrics(captured, roleToId, "on")
        print(
            "batch %s: off(hit5=%s mrr=%s trap=%s) "
            "on(hit5=%s mrr=%s trap=%s) queries=%s"
            % (
                date, off["hit"], off["mrr"], off["trapFail"],
                on["hit"], on["mrr"], on["trapFail"], len(queries),
            )
        )
        return {
            "hit5": on["hit"],
            "mrr": on["mrr"],
            "trapDelta": int(on["trapFail"]) - int(off["trapFail"]),
            "queryCount": len(queries),
        }


def main() -> int:
    result = runReplayObservationSpan(
        PATH, dates=DATES, provider=_measureBatch, source="simulated-ab",
    )
    rows = loadObservations(PATH)
    gate = observationGateFromLedger(PATH)
    print("inserted=%s path=%s" % (len(result["records"]), PATH))
    for row in rows:
        print(
            "row batchId=%s observedAt=%s hit5=%s mrr=%s trapDelta=%s "
            "queryCount=%s simulated=%s source=%s"
            % (
                row.get("batchId"), row.get("observedAt"), row.get("hit5"),
                row.get("mrr"), row.get("trapDelta"), row.get("queryCount"),
                row.get("simulated"), row.get("source"),
            )
        )
    print("gate=%s" % gate)
    assert len(rows) >= 3
    assert all(row.get("simulated") is True for row in rows)
    assert all(int(row.get("queryCount") or 0) == 30 for row in rows)
    assert gate["eligible"] is False
    assert gate["simulatedEligible"] is True
    assert gate["observedDays"] == 14
    assert gate["batches"] >= 3
    assert gate["minQueryCount"] == 30
    assert "simulated" in gate["basis"].lower()
    print("PASS: V3 模拟观察（3 批×30 查询/14 天；simulated 不可过生产门禁）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
