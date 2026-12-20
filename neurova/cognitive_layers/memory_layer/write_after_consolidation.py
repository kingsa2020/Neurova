# -*- coding: utf-8 -*-
"""HS-26 写后自动巩固批窗（默认 off 实验模式）。

- 每 N 轮（按四元作用域计数）触发一次轻量巩固：候选源存活校验 → 常驻答案确定性
  刷新 + 同作用域近重复产物对账（HS-09），零 LLM、不改睡眠批；
- 成本/频率门：每批候选源上限 MAX_CANDIDATE_SOURCES（预算门）、同作用域冷却秒数、
  每小时触发次数上限；任一命中只记 stats 不改数据；
- 源存活：候选源经 freshness.activeMemoryIdsInScope 过滤并如实计数；观察态产物
  含死源证据时不做对账并标 reconcileSkipped="dead_sources"；
- 默认 off：writeAfterConsolidationEnabled 未设/假值直接短路，零轮次计数、零操作
  账本、零行为变化；显式开才由 post_chat 写后步骤调用；
- 观测闭环：每次批窗写 HS-17 memory_operations（operation=consolidate，outcome
  ok/skipped/failed，reason 只含短代码）+ 模块 stats，可由 /memory/operations 读回；
- 不替代睡眠批：睡眠归纳/整理链路保持原样，本模块只做写后低频轻量收口。
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Any, Deque, Dict, Iterable, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

WRITE_AFTER_ENV = "NEUROVA_MEMORY_WRITE_AFTER_CONSOLIDATION"
WRITE_AFTER_EVERY_N_ENV = "NEUROVA_MEMORY_WRITE_AFTER_EVERY_N"
WRITE_AFTER_COOLDOWN_ENV = "NEUROVA_MEMORY_WRITE_AFTER_COOLDOWN_S"
WRITE_AFTER_MAX_RUNS_PER_HOUR_ENV = "NEUROVA_MEMORY_WRITE_AFTER_MAX_RUNS_PER_HOUR"

DEFAULT_EVERY_N_TURNS = 8
DEFAULT_COOLDOWN_S = 300.0
DEFAULT_MAX_RUNS_PER_HOUR = 6
MAX_CANDIDATE_SOURCES = 20
_HOUR_SECONDS = 3600.0

_TRUTHY = ("1", "true", "on", "yes")
_LOCK = threading.RLock()
_TURN_COUNTS: Dict[str, int] = {}
_LAST_RUN_AT: Dict[str, float] = {}
_RUN_WINDOWS: Dict[str, Deque[float]] = {}
_STATS: Dict[str, Any] = {
    "enabled": False,
    "turns": 0,
    "triggers": 0,
    "runs": 0,
    "skippedCooldown": 0,
    "skippedFrequency": 0,
    "sourcesChecked": 0,
    "sourcesAlive": 0,
    "sourcesDeadSkipped": 0,
    "candidateSourcesCapped": 0,
    "standingRefreshed": 0,
    "reconcileMerged": 0,
    "reconcileSkipped": "",
    "observationDeadSources": 0,
    "failures": 0,
    "lastScope": [],
    "lastOutcome": "",
}


def writeAfterConsolidationEnabled() -> bool:
    raw = str(os.environ.get(WRITE_AFTER_ENV, "") or "").strip().lower()
    return raw in _TRUTHY


def writeAfterConsolidationEveryN() -> int:
    raw = str(os.environ.get(WRITE_AFTER_EVERY_N_ENV, "") or "").strip()
    if raw:
        try:
            value = int(raw)
            if value >= 1:
                return value
        except ValueError:
            pass
        logger.warning("非法 %s=%r，回落默认 %d", WRITE_AFTER_EVERY_N_ENV, raw, DEFAULT_EVERY_N_TURNS)
    return DEFAULT_EVERY_N_TURNS


def writeAfterConsolidationCooldownS() -> float:
    raw = str(os.environ.get(WRITE_AFTER_COOLDOWN_ENV, "") or "").strip()
    if raw:
        try:
            value = float(raw)
            if value >= 0.0:
                return value
        except ValueError:
            pass
        logger.warning("非法 %s=%r，回落默认 %s", WRITE_AFTER_COOLDOWN_ENV, raw, DEFAULT_COOLDOWN_S)
    return DEFAULT_COOLDOWN_S


def writeAfterConsolidationMaxRunsPerHour() -> int:
    raw = str(os.environ.get(WRITE_AFTER_MAX_RUNS_PER_HOUR_ENV, "") or "").strip()
    if raw:
        try:
            value = int(raw)
            if value >= 1:
                return value
        except ValueError:
            pass
        logger.warning(
            "非法 %s=%r，回落默认 %d",
            WRITE_AFTER_MAX_RUNS_PER_HOUR_ENV, raw, DEFAULT_MAX_RUNS_PER_HOUR,
        )
    return DEFAULT_MAX_RUNS_PER_HOUR


def resetWriteAfterConsolidationState() -> None:
    """测试/运维复位：清空轮次计数、频率窗与统计。"""
    with _LOCK:
        _TURN_COUNTS.clear()
        _LAST_RUN_AT.clear()
        _RUN_WINDOWS.clear()
        for key, value in list(_STATS.items()):
            _STATS[key] = [] if key == "lastScope" else (0 if isinstance(value, int) else ("" if isinstance(value, str) else value))
        _STATS["enabled"] = False


def writeAfterConsolidationStats() -> Dict[str, Any]:
    with _LOCK:
        snapshot = dict(_STATS)
        snapshot["lastScope"] = list(_STATS.get("lastScope") or [])
        return snapshot


def _normalizeScope(scope: Iterable[Any]) -> Tuple[str, str, str, str]:
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


def _scopeKey(scope: Tuple[str, str, str, str]) -> str:
    return json.dumps(list(scope), ensure_ascii=False, separators=(",", ":"))


@contextmanager
def _scopeContext(manager: Any, scope: Tuple[str, str, str, str]):
    requestScope = getattr(manager, "request_scope", None)
    if callable(requestScope):
        with requestScope(neuser_id=scope[1], user_id=scope[2]):
            yield
    else:
        yield


def _observationEvidenceInScope(graph: Any, scope: Tuple[str, str, str, str]) -> List[str]:
    """收集本作用域观察态产物引用的全部 evidence id（用于源存活校验）。"""
    if graph is None:
        return []
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        OBSERVATION_ENTITY_TYPES,
    )

    evidenceIds: List[str] = []
    for entity in (getattr(graph, "entities", None) or {}).values():
        if str(getattr(entity, "entity_type", "") or "") not in OBSERVATION_ENTITY_TYPES:
            continue
        meta = getattr(entity, "metadata", None)
        if not isinstance(meta, dict):
            continue
        try:
            if normalizeScope(getattr(entity, "scope", None)) != scope:
                continue
        except ValueError:
            continue
        raw = meta.get("evidenceIds") if "evidenceIds" in meta else meta.get("evidence")
        for item in raw if isinstance(raw, (list, tuple)) else []:
            text = str(item or "").strip()
            if text and text not in evidenceIds:
                evidenceIds.append(text)
    return evidenceIds


def _runLightweightConsolidation(
    manager: Any, scope: Tuple[str, str, str, str],
) -> Dict[str, Any]:
    """本轮轻量巩固：候选源存活校验 → 常驻答案刷新 + 近重复对账。"""
    from neurova.cognitive_layers.memory_layer.freshness import activeMemoryIdsInScope
    from neurova.cognitive_layers.memory_layer.standing_answers import (
        _memoriesInScope,
        refreshStandingAnswers,
        standingGateEnabled,
    )
    import time as _time

    startedAt = _time.perf_counter()
    liveIds = activeMemoryIdsInScope(manager, scope)
    scopeRows = _memoriesInScope(manager, scope)
    candidates: List[Any] = []
    for memory in scopeRows.values():
        metadata = getattr(memory, "metadata", None) or {}
        kind = (metadata.get("_triage") or {}).get("kind")
        if kind in ("chatter", "restates"):
            continue
        if len(str(getattr(memory, "content", "") or "").strip()) < 6:
            continue
        candidates.append(memory)
    candidates.sort(key=lambda mem: (
        -float(getattr(mem, "temperature", 0.0) or 0.0),
        str(getattr(mem, "id", "") or ""),
    ))
    capped = candidates[:MAX_CANDIDATE_SOURCES]
    cappedOut = max(0, len(candidates) - len(capped))
    aliveCandidates = [
        mem for mem in capped
        if str(getattr(mem, "id", "") or "") in liveIds
    ]
    deadSkipped = len(capped) - len(aliveCandidates)

    standingTopics: List[str] = []
    if aliveCandidates and standingGateEnabled():
        with _scopeContext(manager, scope):
            standingTopics = list(refreshStandingAnswers(manager, chat_scope=scope[3]) or [])

    reconcileMerged = 0
    reconcileSkipped = ""
    observationDeadSources = 0
    try:
        from neurova.cognitive_layers.memory_layer.near_duplicate_reconcile import (
            reconcileNearDuplicateObservations,
        )
        from neurova.cognitive_layers.memory_layer.sleep_induction import (
            get_dependency_graph_safe,
        )

        graph = get_dependency_graph_safe()
        if graph is not None:
            evidenceIds = _observationEvidenceInScope(graph, scope)
            deadEvidence = [item for item in evidenceIds if item not in liveIds]
            if deadEvidence:
                observationDeadSources = len(deadEvidence)
                reconcileSkipped = "dead_sources"
            elif evidenceIds:
                with _scopeContext(manager, scope):
                    reconcileResult = reconcileNearDuplicateObservations(
                        graph, scope, manager=manager,
                    )
                reconcileMerged = int(reconcileResult.get("merged") or 0)
    except Exception as exc:  # noqa: BLE001 - 对账失败如实记入结果，不阻断常驻刷新
        logger.warning("写后巩固近重复对账失败: %s", exc)
        reconcileSkipped = f"error:{type(exc).__name__}"

    outcome = "ok" if (standingTopics or reconcileMerged > 0) else "skipped"
    reason = (
        f"write_after:standing={len(standingTopics)},reconcile={reconcileMerged},"
        f"sources={len(aliveCandidates)}/{len(capped)},dead={deadSkipped}"
    )
    from neurova.cognitive_layers.memory_layer.memory_operation_log import (
        OUTCOME_OK,
        OUTCOME_SKIPPED,
        OPERATION_CONSOLIDATE,
        recordMemoryOperation,
    )

    recordMemoryOperation(
        OPERATION_CONSOLIDATE,
        OUTCOME_OK if outcome == "ok" else OUTCOME_SKIPPED,
        reason=reason,
        durationMs=(_time.perf_counter() - startedAt) * 1000.0,
        scope=scope,
    )
    return {
        "sourcesChecked": len(capped),
        "sourcesAlive": len(aliveCandidates),
        "sourcesDeadSkipped": deadSkipped,
        "candidateSourcesCapped": cappedOut,
        "standingRefreshed": len(standingTopics),
        "reconcileMerged": reconcileMerged,
        "reconcileSkipped": reconcileSkipped,
        "observationDeadSources": observationDeadSources,
        "outcome": outcome,
    }


def noteWriteAfterTurn(
    manager: Any, scope: Iterable[Any], *, now: Optional[float] = None,
) -> Dict[str, Any]:
    """记录一轮写后事件；达到 N 轮且通过冷却/频率门时触发轻量巩固。"""
    if not writeAfterConsolidationEnabled():
        return {"enabled": False, "triggered": False}
    scopeTuple = _normalizeScope(scope)
    key = _scopeKey(scopeTuple)
    nowTs = float(time.time() if now is None else now)
    everyN = writeAfterConsolidationEveryN()
    cooldown = writeAfterConsolidationCooldownS()
    maxRuns = writeAfterConsolidationMaxRunsPerHour()

    with _LOCK:
        _STATS["enabled"] = True
        _STATS["turns"] += 1
        count = _TURN_COUNTS.get(key, 0) + 1
        if count < everyN:
            _TURN_COUNTS[key] = count
            return {
                "enabled": True,
                "triggered": False,
                "turns": count,
                "needed": everyN,
                "stats": writeAfterConsolidationStats(),
            }
        _TURN_COUNTS[key] = 0
        lastRun = _LAST_RUN_AT.get(key)
        if lastRun is not None and cooldown > 0 and nowTs - lastRun < cooldown:
            _STATS["skippedCooldown"] += 1
            return {
                "enabled": True,
                "triggered": False,
                "skipped": "cooldown",
                "turns": 0,
                "needed": everyN,
                "stats": writeAfterConsolidationStats(),
            }
        window = _RUN_WINDOWS.setdefault(key, deque())
        while window and nowTs - window[0] >= _HOUR_SECONDS:
            window.popleft()
        if len(window) >= maxRuns:
            _STATS["skippedFrequency"] += 1
            return {
                "enabled": True,
                "triggered": False,
                "skipped": "frequency",
                "turns": 0,
                "needed": everyN,
                "stats": writeAfterConsolidationStats(),
            }
        window.append(nowTs)
        _LAST_RUN_AT[key] = nowTs
        _STATS["triggers"] += 1
        _STATS["runs"] += 1
        _STATS["lastScope"] = list(scopeTuple)

    try:
        result = _runLightweightConsolidation(manager, scopeTuple)
    except Exception as exc:  # noqa: BLE001 - 批窗故障必须留痕、不阻断写后主链
        logger.warning("写后自动巩固批窗失败（不阻断主链）: %s", exc)
        with _LOCK:
            _STATS["failures"] += 1
            _STATS["lastOutcome"] = f"failed:{type(exc).__name__}"
        try:
            from neurova.cognitive_layers.memory_layer.memory_operation_log import (
                OUTCOME_FAILED,
                OPERATION_CONSOLIDATE,
                recordMemoryOperation,
            )

            recordMemoryOperation(
                OPERATION_CONSOLIDATE, OUTCOME_FAILED,
                reason=f"write_after:failed:{type(exc).__name__}",
                scope=scopeTuple,
            )
        except Exception as opExc:  # noqa: BLE001 - 账本失败不再覆盖原始异常记录
            logger.warning("写后巩固失败记账异常: %s", opExc)
        with _LOCK:
            snapshot = writeAfterConsolidationStats()
        return {
            "enabled": True,
            "triggered": True,
            "failed": True,
            "error": type(exc).__name__,
            "stats": snapshot,
        }

    with _LOCK:
        _STATS["sourcesChecked"] += int(result.get("sourcesChecked") or 0)
        _STATS["sourcesAlive"] += int(result.get("sourcesAlive") or 0)
        _STATS["sourcesDeadSkipped"] += int(result.get("sourcesDeadSkipped") or 0)
        _STATS["candidateSourcesCapped"] += int(result.get("candidateSourcesCapped") or 0)
        _STATS["standingRefreshed"] += int(result.get("standingRefreshed") or 0)
        _STATS["reconcileMerged"] += int(result.get("reconcileMerged") or 0)
        _STATS["reconcileSkipped"] = str(result.get("reconcileSkipped") or "")
        _STATS["observationDeadSources"] += int(result.get("observationDeadSources") or 0)
        _STATS["lastOutcome"] = str(result.get("outcome") or "")
        snapshot = writeAfterConsolidationStats()
    return {
        "enabled": True,
        "triggered": True,
        "turns": 0,
        "needed": everyN,
        "result": result,
        "stats": snapshot,
    }
