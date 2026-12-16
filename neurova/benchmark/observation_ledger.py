# -*- coding: utf-8 -*-
"""M1 观察台账（JSONL）：两周模拟数据注入、幂等读取与门禁判定。

台账只存观察读数，不存 CoT；注入记录强制 `simulated=true`，供开发环境用
回溯日期验证门禁逻辑，不能冒充生产观察期。生产翻默认仍由人工拍板。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from neurova.benchmark.recall_observation_gate import evaluateObservationGate

SIMULATED_SOURCE = "simulated-fixture"
DEFAULT_METRICS = {
    "hit5": 0.80, "mrr": 0.6789, "trapDelta": 0, "queryCount": 30,
}


def loadObservations(path: Any) -> List[Dict[str, Any]]:
    """读 JSONL 台账；不存在返回空；坏行显式报错（不静默跳过）。"""
    target = Path(path)
    if not target.exists():
        return []
    records: List[Dict[str, Any]] = []
    for lineNumber, line in enumerate(
        target.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(
                "观察台账第 %s 行不是合法 JSON: %s" % (lineNumber, exc)
            ) from exc
        if not isinstance(row, dict):
            raise ValueError("观察台账第 %s 行不是对象" % lineNumber)
        records.append(row)
    return records


def appendObservation(path: Any, record: Mapping[str, Any]) -> Dict[str, Any]:
    """追加一条观察读数；关键字段缺失显式拒绝。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    row = dict(record)
    for key in ("observedAt", "hit5", "mrr", "trapDelta", "queryCount"):
        if key not in row:
            raise ValueError("观察记录缺字段: %s" % key)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return row


def injectObservationWindow(
    path: Any,
    *,
    start: str,
    batches: int = 3,
    spacingDays: int = 7,
    metrics: Mapping[str, Any] | None = None,
    simulated: bool = True,
) -> List[Dict[str, Any]]:
    """从 `start` 起按 `spacingDays` 注入 `batches` 批；按 batchId 幂等。"""
    target = Path(path)
    startAt = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
    values = dict(DEFAULT_METRICS)
    values.update(dict(metrics or {}))
    existing = {
        str(row.get("batchId") or "") for row in loadObservations(target)
    }
    inserted: List[Dict[str, Any]] = []
    for index in range(max(1, int(batches))):
        observedAt = startAt + timedelta(days=index * max(0, int(spacingDays)))
        batchId = "sim-%s-%s" % (startAt.date().isoformat(), index)
        if batchId in existing:
            continue
        row = appendObservation(target, {
            "batchId": batchId,
            "observedAt": observedAt.isoformat(),
            "hit5": float(values["hit5"]),
            "mrr": float(values["mrr"]),
            "trapDelta": int(values["trapDelta"]),
            "queryCount": int(values.get("queryCount") or 0),
            "simulated": bool(simulated),
            "source": SIMULATED_SOURCE,
        })
        inserted.append(row)
    return inserted


def observationGateFromLedger(path: Any) -> Dict[str, Any]:
    """台账 → 观察期门禁判定。"""
    return evaluateObservationGate(loadObservations(path))
