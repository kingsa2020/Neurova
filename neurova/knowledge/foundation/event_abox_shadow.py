# -*- coding: utf-8 -*-
"""D-24 shadow 报表（G1/G3/G4/G5 可自动读；G2/G6/G7/G8 人工项明示）。

输入：Prometheus 文本（/metrics）+ knowledge_facts.db（activities 采样）。
输出：逐门读数与 pass/unknown；**不把 unknown 当 pass**，也不合成缺失数据。
"""

from __future__ import annotations

import datetime
import re
from typing import Any, Dict, List, Optional

_LINE_RE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(?P<labels>[^}]*)\})?\s+(?P<value>[-+0-9.eE]+)$")
_LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def parseMetricsText(text: str) -> List[Dict[str, Any]]:
    out = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _LINE_RE.match(line)
        if not match:
            continue
        labels = dict(_LABEL_RE.findall(match.group("labels") or ""))
        try:
            value = float(match.group("value"))
        except ValueError:
            continue
        out.append({"name": match.group("name"), "labels": labels, "value": value})
    return out


def _sumBy(samples: List[Dict[str, Any]], name: str, **labels) -> float:
    total = 0.0
    for sample in samples:
        if sample["name"] != name:
            continue
        if all(str(sample["labels"].get(k)) == str(v) for k, v in labels.items()):
            total += sample["value"]
    return total


def _p95(samples: List[Dict[str, Any]], mode: str, phase: str) -> Optional[float]:
    buckets = []
    total = _sumBy(samples, "neurova_event_abox_duration_seconds_count",
                   mode=mode, phase=phase)
    if not total:
        return None
    for sample in samples:
        if sample["name"] != "neurova_event_abox_duration_seconds_bucket":
            continue
        if sample["labels"].get("mode") != mode or sample["labels"].get("phase") != phase:
            continue
        try:
            le = float(sample["labels"].get("le", "inf"))
        except ValueError:
            continue
        buckets.append((le, sample["value"]))
    buckets.sort()
    target = total * 0.95
    for le, cumulative in buckets:
        if cumulative >= target:
            return le
    return None


def _activityWindow(store: Any) -> Dict[str, Any]:
    with store._lock:
        row = store._conn.execute(
            "SELECT COUNT(*) AS n, MIN(started_at) AS first, MAX(started_at) AS last,"
            " COUNT(DISTINCT tenant_id) AS tenants"
            " FROM knowledge_activities WHERE activity_kind = 'extract'").fetchone()
    first = str(row["first"] or "")
    last = str(row["last"] or "")
    spanDays = 0.0
    if first and last:
        try:
            start = datetime.datetime.fromisoformat(first.replace("Z", "+00:00"))
            end = datetime.datetime.fromisoformat(last.replace("Z", "+00:00"))
            spanDays = max(0.0, (end - start).total_seconds() / 86400.0)
        except ValueError:
            spanDays = 0.0
    return {"extract_activities": int(row["n"] or 0), "span_days": round(spanDays, 2),
            "tenants": int(row["tenants"] or 0)}


def buildShadowReport(metricsText: str, store: Any,
                      *, mode: str = "shadow",
                      minItems: int = 30000, minDays: float = 30.0,
                      minTenants: int = 3, maxDropRate: float = 0.05,
                      minRebuildRate: float = 0.99) -> Dict[str, Any]:
    samples = parseMetricsText(metricsText)
    window = _activityWindow(store)
    events = _sumBy(samples, "neurova_event_abox_events_total", mode=mode)
    droppedReasons = {}
    for sample in samples:
        if sample["name"] == "neurova_event_abox_dropped_total":
            reason = sample["labels"].get("reason") or "unknown"
            droppedReasons[reason] = droppedReasons.get(reason, 0.0) + sample["value"]
    dropped = sum(droppedReasons.values())
    triggers = _sumBy(samples, "neurova_event_abox_triggers_total", mode=mode)
    if not triggers:
        triggers = events + dropped
    dropRate = (dropped / triggers) if triggers else None
    same = _sumBy(samples, "neurova_event_abox_rebuild_same_total", outcome="same")
    changed = _sumBy(samples, "neurova_event_abox_rebuild_same_total", outcome="changed")
    rebuildRate = (same / (same + changed)) if (same + changed) else None
    g1Pass = (window["extract_activities"] >= minItems
              or window["span_days"] >= minDays) and window["tenants"] >= minTenants
    return {
        "g1": {**window, "minItems": minItems, "minDays": minDays,
               "minTenants": minTenants, "pass": g1Pass},
        "g2": {"manual": True, "note": "人工抽样 200 条核对参与者/时间是否在原文"},
        "g3": {"events": events, "dropped": dropped, "triggers": triggers,
               "dropRate": round(dropRate, 4) if dropRate is not None else None,
               "reasons": droppedReasons, "maxDropRate": maxDropRate,
               "pass": (dropRate is not None and dropRate <= maxDropRate)
               if triggers else None},
        "g4": {"same": same, "changed": changed,
               "rebuildRate": round(rebuildRate, 4) if rebuildRate is not None else None,
               "minRebuildRate": minRebuildRate,
               "pass": (rebuildRate is not None and rebuildRate >= minRebuildRate)
               if (same + changed) else None},
        "g5": {"mode": mode,
               "buildP95": _p95(samples, mode, "build"),
               "writeP95": _p95(samples, mode, "write"),
               "note": "需 off 基线同批采集；本报表只给现值，不判 pass"},
        "g6": {"manual": True, "note": "存储增长/每条目事件事实数需按库采样"},
        "g7": {"manual": True, "note": "E2/E3 红 #16 与灰度期回归记录"},
        "g8": {"manual": True, "note": "off 后 5 分钟停写演练记录"},
    }
