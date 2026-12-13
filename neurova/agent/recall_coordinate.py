# -*- coding: utf-8 -*-
"""M1 A0：召回坐标融合（S1 shadow 隔离）。

S1 的硬约束是**只读**：旧 `NeurovaRecallEngine._fuseResults/_rrf_fusion`
会原地写 `RecalledMemory.score` 并覆盖 `last_trace`。本模块先复制候选与
score 快照，在副本上做 RRF，返回旧快照 / 新排序 / 分歧读数，绝不改旧
对象或调用方 trace。
"""
from __future__ import annotations

import math
import os
from collections import deque
from copy import copy
from itertools import combinations
from typing import Any, Deque, Dict, List, Mapping, Sequence, Tuple

RRF_K = 60

#: S1 shadow 开关；只记录，不改变用户可见结果。
SHADOW_ENV = "NEUROVA_RECALL_FUSION_V2"

#: S4 配对延迟基线诊断开关；默认关（生产不付双跑成本）。
PAIR_BASELINE_ENV = "NEUROVA_RECALL_FUSION_BASELINE"

_ID_KEYS = ("memory_id", "knowledge_id", "fact_id", "id")


FUSION_MODES = ("off", "shadow", "on")


def fusionMode() -> str:
    """召回融合模式：`off`（默认）/ `shadow`（只记录）/ `on`（新秩融合）。"""
    value = str(os.environ.get(SHADOW_ENV) or "off").strip().lower()
    if value in FUSION_MODES:
        return value
    if value in ("1", "true", "yes"):
        return "on"
    return "off"


def shadowFusionEnabled() -> bool:
    """S1 shadow 是否开启（`shadow`/`on` 均开；默认关）。"""
    return fusionMode() in ("shadow", "on")


def pairBaselineEnabled() -> bool:
    """S4 是否在同请求跑旧融合取配对延迟基线（诊断开关，默认关）。"""
    value = str(os.environ.get(PAIR_BASELINE_ENV) or "").strip().lower()
    return value in ("1", "true", "yes", "on")


class FusionWindow:
    """S4 滚动窗口：3×100 次融合的错误率 + p95 延迟熔断判据。

    - 错误率：每 100 次一块，三块都 >1% 才触发；
    - 延迟：最近 300 次 p95 > `MAX_P95_MS` 触发（绝对上限；2× legacy 的
      配对基线需要同一请求跑两套融合，当前未做，文档已标部分）。
    """

    WINDOW_SIZE = 100
    WINDOW_COUNT = 3
    ERROR_RATE = 0.01
    MAX_P95_MS = 50.0
    PAIRED_MIN_SAMPLES = 100
    PAIRED_RATIO = 2.0
    PAIRED_MIN_LEGACY_MS = 0.5

    def __init__(self) -> None:
        self._rows: Deque[Tuple[bool, float]] = deque(
            maxlen=self.WINDOW_SIZE * self.WINDOW_COUNT
        )
        self._pairs: Deque[Tuple[float, float]] = deque(maxlen=self.WINDOW_SIZE)

    def record(self, ok: bool, elapsedMs: float) -> None:
        self._rows.append((bool(ok), max(0.0, float(elapsedMs))))

    def recordPair(self, fusionMs: float, legacyMs: float) -> None:
        """记录同请求配对样本：新融合耗时 vs 旧融合基线耗时。"""
        self._pairs.append((max(0.0, float(fusionMs)), max(0.0, float(legacyMs))))

    @staticmethod
    def _percentile(values: List[float], ratio: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        index = max(0, min(len(ordered) - 1, math.ceil(ratio * len(ordered)) - 1))
        return ordered[index]

    def _blocks(self) -> List[List[Tuple[bool, float]]]:
        rows = list(self._rows)
        return [
            rows[index:index + self.WINDOW_SIZE]
            for index in range(0, len(rows), self.WINDOW_SIZE)
        ]

    def shouldTrip(self) -> bool:
        rows = list(self._rows)
        if len(rows) >= self.WINDOW_SIZE * self.WINDOW_COUNT:
            blocks = self._blocks()
            if all(
                sum(1 for ok, _ in block if not ok) / max(1, len(block)) > self.ERROR_RATE
                for block in blocks
            ):
                return True
            p95 = self._percentile([elapsed for _, elapsed in rows], 0.95)
            if p95 > self.MAX_P95_MS:
                return True
        pairs = list(self._pairs)
        if len(pairs) >= self.PAIRED_MIN_SAMPLES:
            fusionP95 = self._percentile([fusion for fusion, _ in pairs], 0.95)
            legacyP95 = self._percentile([legacy for _, legacy in pairs], 0.95)
            if (
                legacyP95 >= self.PAIRED_MIN_LEGACY_MS
                and fusionP95 > self.PAIRED_RATIO * legacyP95
            ):
                return True
        return False

    def readout(self) -> Dict[str, Any]:
        rows = list(self._rows)
        errors = sum(1 for ok, _ in rows if not ok)
        pairs = list(self._pairs)
        fusionP95 = self._percentile([fusion for fusion, _ in pairs], 0.95)
        legacyP95 = self._percentile([legacy for _, legacy in pairs], 0.95)
        return {
            "count": len(rows),
            "errorRate": round(errors / len(rows), 4) if rows else 0.0,
            "p95Ms": round(self._percentile([elapsed for _, elapsed in rows], 0.95), 2),
            "tripped": self.shouldTrip(),
            "windowSize": self.WINDOW_SIZE,
            "windowCount": self.WINDOW_COUNT,
            "maxP95Ms": self.MAX_P95_MS,
            "pairedCount": len(pairs),
            "pairedP95Ms": round(fusionP95, 2),
            "legacyP95Ms": round(legacyP95, 2),
            "pairedRatio": (
                round(fusionP95 / legacyP95, 4)
                if legacyP95 >= self.PAIRED_MIN_LEGACY_MS
                else None
            ),
            "pairedRatioLimit": self.PAIRED_RATIO,
            "pairedMinSamples": self.PAIRED_MIN_SAMPLES,
            "pairedMinLegacyMs": self.PAIRED_MIN_LEGACY_MS,
        }


def memoryKey(row: Any) -> str:
    """跨源条目身份：与链级融合同一组键，避免第二份 id 口径。"""
    if isinstance(row, Mapping):
        for key in _ID_KEYS:
            value = row.get(key)
            if value:
                return str(value)
        return ""
    for key in _ID_KEYS:
        value = getattr(row, key, None)
        if value:
            return str(value)
    return ""


def _memoryId(row: Any) -> str:
    return memoryKey(row)


def _memoryScore(row: Any) -> float:
    value = row.get("score", 0.0) if isinstance(row, Mapping) else getattr(row, "score", 0.0)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _rankedId(item: Any) -> str:
    if isinstance(item, Mapping):
        return str(item.get("memory_id") or item.get("id") or "")
    if isinstance(item, (tuple, list)) and item:
        return str(item[0] or "")
    return str(item or "")


def shadowFuseRecallSources(
    legacyMemories: Sequence[Any],
    routes: Sequence[Mapping[str, Any]],
    *,
    limit: int = 10,
    k: int = RRF_K,
    weights: Mapping[str, float] | None = None,
    trace: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """在副本上做加权 RRF shadow，返回旧快照、新结果与分歧读数。

    - `legacyMemories` 不被修改；`trace` 不被修改（只取快照用于断言）。
    - `routes`: `{"source": str, "ranked": [(memory_id, score), ...]}`；
      只用**秩**，不使用 legacy score 或 ranked score。
    - 未命中任何 route 的旧行不进入 shadow；没有 route 时 shadow 为空。
    """
    legacySnapshot = [(_memoryId(m), _memoryScore(m)) for m in legacyMemories]
    traceBefore = dict(trace) if trace is not None else None

    copies = [copy(m) for m in legacyMemories]
    byId = {_memoryId(m): m for m in copies if _memoryId(m)}
    fused: Dict[str, float] = {mid: 0.0 for mid in byId}
    hits: set[str] = set()

    for route in routes or []:
        source = str(route.get("source") or "")
        weight = float((weights or {}).get(source, 1.0))
        if weight <= 0.0:
            continue
        for rank, item in enumerate(route.get("ranked") or [], start=1):
            mid = _rankedId(item)
            if mid in fused:
                fused[mid] += weight / (k + rank)
                hits.add(mid)

    ordered = sorted(
        ((mid, score) for mid, score in fused.items() if mid in hits),
        key=lambda pair: (-pair[1], pair[0]),
    )[: max(0, int(limit))]

    shadow = []
    for mid, score in ordered:
        row = byId[mid]
        if isinstance(row, Mapping):
            row = dict(row)
            row["score"] = float(score)
        else:
            row.score = float(score)
        shadow.append(row)

    legacyTop = [mid for mid, _ in legacySnapshot[: max(0, int(limit))]]
    shadowTop = [_memoryId(row) for row in shadow]

    legacySet, shadowSet = set(legacyTop), set(shadowTop)
    union = legacySet | shadowSet
    topOverlap = 1.0 if not union else len(legacySet & shadowSet) / len(union)
    common = legacySet & shadowSet
    legacyRank = {mid: index for index, mid in enumerate(legacyTop)}
    shadowRank = {mid: index for index, mid in enumerate(shadowTop)}
    concordant = discordant = 0
    for left, right in combinations(sorted(common), 2):
        leftBefore = legacyRank[left] < legacyRank[right]
        rightBefore = shadowRank[left] < shadowRank[right]
        if leftBefore == rightBefore:
            concordant += 1
        else:
            discordant += 1
    pairs = concordant + discordant
    kendallTau = 1.0 if pairs == 0 else (concordant - discordant) / pairs
    return {
        "legacy": legacySnapshot,
        "shadow": shadow,
        "divergence": {
            "legacyTop": legacyTop,
            "shadowTop": shadowTop,
            "legacyScores": dict(legacySnapshot),
            "topOverlap": round(topOverlap, 4),
            "kendallTau": round(kendallTau, 4),
            "commonCount": len(common),
            "traceUnchanged": trace == traceBefore if trace is not None else True,
        },
    }


def fuseRecallSources(
    results: Sequence[Any],
    *,
    limit: int = 10,
    weights: Mapping[str, float] | None = None,
) -> Dict[str, Any]:
    """对一组 `RetrievalResult` 做跨源 RRF shadow（只读）。

    扁平化各结果 `memories`、按 `memoryKey` 去重，route 的来源即
    `RetrievalResult.source`。返回 `shadowFuseRecallSources` 的结果，外加
    `candidateCount` 与 `routes`。不修改任何 `RetrievalResult.memories`。
    """
    candidates: List[Any] = []
    seen: set[str] = set()
    routes: List[Dict[str, Any]] = []
    for result in results or []:
        rows = list(getattr(result, "memories", None) or [])
        ranked: List[tuple[str, float]] = []
        for row in rows:
            mid = memoryKey(row)
            if not mid:
                continue
            ranked.append((mid, _memoryScore(row)))
            if mid not in seen:
                seen.add(mid)
                candidates.append(row)
        if ranked:
            routes.append({
                "source": str(getattr(result, "source", "") or "unknown"),
                "ranked": ranked,
            })
    out = shadowFuseRecallSources(candidates, routes, limit=limit, weights=weights)
    out["candidateCount"] = len(candidates)
    out["routes"] = [route["source"] for route in routes]
    return out
