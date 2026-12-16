# -*- coding: utf-8 -*-
"""M1 A0：召回坐标融合（S1 shadow 隔离）。

S1 的硬约束是**只读**：旧 `NeurovaRecallEngine._fuseResults/_rrf_fusion`
会原地写 `RecalledMemory.score` 并覆盖 `last_trace`。本模块先复制候选与
score 快照，在副本上做 RRF，返回旧快照 / 新排序 / 分歧读数，绝不改旧
对象或调用方 trace。
"""
from __future__ import annotations

import json
import math
import os
from collections import deque
from copy import copy
from itertools import combinations
from typing import Any, Deque, Dict, List, Mapping, Sequence, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

RRF_K = 60

#: M1 共享坐标：不同 kind 的 raw score 不直接比；校准后统一到 0..1。
SCORE_KINDS = ("relevance", "temperature", "confidence", "activation")
SOURCE_TRUST = {
    "annotation": 1.0,
    "knowledgeretriever": 0.8,
    "knowledge": 0.8,
    "tkgretriever": 0.7,
    "graphretriever": 0.6,
    "unified": 0.5,
    "moeretriever": 0.5,
    "cache": 0.4,
    "fallback": 0.3,
}
SOURCE_SCORE_KIND = {
    "moeretriever": "activation",
    "cache": "confidence",
    "fallback": "confidence",
    "annotation": "relevance",
}

#: S1 shadow 开关；只记录，不改变用户可见结果。
SHADOW_ENV = "NEUROVA_RECALL_FUSION_V2"

_ID_KEYS = ("memory_id", "knowledge_id", "fact_id", "id")


FUSION_MODES = ("off", "shadow", "on")

#: S2 灰度：JSON 对象把 `tenant` / `tenant:agent` / `*:agent` 映射到模式；
#: 未命中回全局 env（进程级）。非法 JSON/非法值一律忽略，不阻断检索。
SCOPES_ENV = "NEUROVA_RECALL_FUSION_V2_SCOPES"


def _normalizeMode(value: str) -> str:
    raw = str(value or "").strip().lower()
    if raw in FUSION_MODES:
        return raw
    if raw in ("1", "true", "yes"):
        return "on"
    return "off"


def fusionMode(tenantId: str = "", agentId: str = "") -> str:
    """召回融合模式：`off` / `shadow`（只记录）/ `on`（新秩融合，默认）。

    `SCOPES_ENV` 的显式租户/agent 映射优先；未命中时若 S3 金丝雀开启且
    该作用域风险低 + opt-in，可提升为 `on`；否则回落进程级 `SHADOW_ENV`。
    """
    base = _normalizeMode(os.environ.get(SHADOW_ENV) or "on")
    tenant = str(tenantId or "").strip()
    agent = str(agentId or "").strip()
    scopesRaw = os.environ.get(SCOPES_ENV)
    if scopesRaw and (tenant or agent):
        try:
            scopes = json.loads(scopesRaw)
        except (TypeError, ValueError):
            scopes = None
        if isinstance(scopes, dict):
            for key in (f"{tenant}:{agent}", tenant, f"*:{agent}", "*"):
                if key and key in scopes:
                    return _normalizeMode(str(scopes[key]))
    if tenant or agent:
        try:
            from neurova.agent.recall_canary import (
                canaryEligible,
                canaryEnabled,
                canaryStopped,
            )

            if (
                canaryEnabled()
                and canaryEligible(tenant, agent).get("eligible")
                and not canaryStopped(tenant, agent)
            ):
                return "on"
        except Exception as exc:  # noqa: BLE001 - 金丝雀评估故障回落基础模式
            logger.debug("金丝雀评估失败，回落基础模式: %s", exc)
    return base


def fusionModeForContext(context: Any) -> str:
    """按检索上下文 metadata 的 tenant/agent 选模式；无 metadata 回全局。"""
    metadata = getattr(context, "metadata", None) or {}
    if not isinstance(metadata, Mapping):
        return fusionMode()
    return fusionMode(
        tenantId=str(metadata.get("tenant_id") or ""),
        agentId=str(metadata.get("agent_id") or ""),
    )


def shadowFusionEnabled() -> bool:
    """S1 shadow 是否开启（`shadow`/`on` 均开；默认关）。"""
    return fusionMode() in ("shadow", "on")


class FusionWindow:
    """S4 滚动窗口：3×100 次融合的错误率 + p95 延迟熔断判据。

    - 错误率：每 100 次一块，三块都 >1% 才触发；
    - 延迟：最近 300 次 p95 > `MAX_P95_MS` 触发（绝对上限）。
    """

    WINDOW_SIZE = 100
    WINDOW_COUNT = 3
    ERROR_RATE = 0.01
    MAX_P95_MS = 50.0

    def __init__(self) -> None:
        self._rows: Deque[Tuple[bool, float]] = deque(
            maxlen=self.WINDOW_SIZE * self.WINDOW_COUNT
        )

    def record(self, ok: bool, elapsedMs: float) -> None:
        self._rows.append((bool(ok), max(0.0, float(elapsedMs))))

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
        return False

    def readout(self) -> Dict[str, Any]:
        rows = list(self._rows)
        errors = sum(1 for ok, _ in rows if not ok)
        return {
            "count": len(rows),
            "errorRate": round(errors / len(rows), 4) if rows else 0.0,
            "p95Ms": round(self._percentile([elapsed for _, elapsed in rows], 0.95), 2),
            "tripped": self.shouldTrip(),
            "windowSize": self.WINDOW_SIZE,
            "windowCount": self.WINDOW_COUNT,
            "maxP95Ms": self.MAX_P95_MS,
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


def scoreKindOf(source: str) -> str:
    """源 → scoreKind；未知源按 relevance（秩可比，不拿 raw score 猜量纲）。"""
    key = str(source or "").strip().lower()
    return SOURCE_SCORE_KIND.get(key, "relevance")


def trustOf(source: str) -> float:
    """源信任先验；仅用于坐标读数/权重，不替代反馈校准。"""
    return float(SOURCE_TRUST.get(str(source or "").strip().lower(), 0.5))


def _coordinateRecency(row: Any) -> Any:
    """从行字段取 recency 读数：显式值优先，其次最近访问/更新时间。"""
    if not isinstance(row, Mapping):
        return None
    for key in ("recency", "last_accessed_at", "updated_at", "created_at"):
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def _coordinateScope(row: Any) -> str:
    """从行/元数据取 scope 字符串；列表形态按冒号拼接。"""
    if not isinstance(row, Mapping):
        return ""
    metadata = row.get("metadata")
    if not isinstance(metadata, Mapping):
        metadata = {}
    for value in (
        row.get("scope"),
        metadata.get("scope"),
        metadata.get("chat_scope"),
        row.get("chat_scope"),
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (list, tuple)) and value:
            joined = ":".join(
                str(part) for part in value if part not in (None, "")
            )
            if joined:
                return joined
    return ""


def calibrateRows(
    rows: Sequence[Any],
    *,
    sourceOf: Any,
    scoreOf: Any,
    kindOf: Any,
    limit: int = 0,
) -> List[Dict[str, Any]]:
    """把一批异构行按 kind 分组、组内秩归一，再跨组按校准分排序。

    同一 kind 内才比较 raw score；跨 kind 只比较 `calibratedScore`（0..1），
    从而消灭“温度 90 压过 relevance 0.9”这类量纲错配。
    """
    grouped: Dict[str, List[Tuple[int, Any, str, float]]] = {}
    for index, row in enumerate(rows or []):
        source = str(sourceOf(row) or "")
        kind = str(kindOf(row) or "relevance")
        if kind not in SCORE_KINDS:
            kind = "relevance"
        score = scoreOf(row)
        grouped.setdefault(kind, []).append((index, row, source, score))

    calibrated: List[Tuple[float, float, int, Dict[str, Any]]] = []
    for kind, group in grouped.items():
        group.sort(key=lambda item: (-float(item[3]), item[0]))
        size = max(1, len(group))
        for rank, (index, row, source, score) in enumerate(group, start=1):
            coordinate = dict(row) if isinstance(row, Mapping) else {"value": row}
            coordinate["scoreKind"] = kind
            coordinate["source"] = source
            coordinate["rank"] = rank
            coordinate["calibratedScore"] = round(1.0 - (rank - 1) / size, 4)
            coordinate["trust"] = trustOf(source)
            coordinate["recency"] = _coordinateRecency(coordinate)
            coordinate["scope"] = _coordinateScope(coordinate)
            coordinate["time"] = coordinate.get("created_at") or coordinate.get("time") or ""
            calibrated.append((coordinate["calibratedScore"], float(score), index, coordinate))

    calibrated.sort(key=lambda item: (-item[0], -item[1], item[2]))
    out = [coordinate for _, _, _, coordinate in calibrated]
    return out[: max(0, int(limit))] if limit else out


def recallCoordinates(results: Sequence[Any], *, limit: int = 10) -> List[Dict[str, Any]]:
    """`RetrievalResult` 列表 → M1 坐标读数（id/source/rank/kind/校准分/信任/时间）。"""
    flat: List[Any] = []
    sourceByRow: Dict[int, str] = {}
    for result in results or []:
        source = str(getattr(result, "source", "") or "")
        for row in list(getattr(result, "memories", None) or []):
            sourceByRow[id(row)] = source
            flat.append(row)
    kindByRow = {id(row): scoreKindOf(sourceByRow.get(id(row), "")) for row in flat}

    def sourceOf(row: Any) -> str:
        return sourceByRow.get(id(row), "")

    def scoreOf(row: Any) -> float:
        return _memoryScore(row)

    def kindOf(row: Any) -> str:
        return kindByRow.get(id(row), "relevance")

    coordinates = calibrateRows(
        flat, sourceOf=sourceOf, scoreOf=scoreOf, kindOf=kindOf, limit=limit)
    for coordinate in coordinates:
        for key in ("id", "memory_id", "knowledge_id", "fact_id"):
            if key in coordinate:
                coordinate["id"] = str(coordinate.get(key) or "")
                break
    return coordinates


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
    out["coordinates"] = recallCoordinates(results, limit=limit)
    return out
