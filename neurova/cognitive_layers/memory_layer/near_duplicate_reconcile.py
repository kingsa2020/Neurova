# -*- coding: utf-8 -*-
"""近重复对账与证据迁移（HS-09）——睡眠/归纳合入前的确定性收口单点。

职责（全部同作用域隔离、确定性零 LLM 为默认）：
- **候选对账**：同作用域、同实体类型的观察态产物（schema / core_schema）两两比对——
  ``judgeClauseConflict`` 命中 → 冲突候选（默认不自动合并，只记 trace/audit）；
  归一化文本编辑相似度 ≥ ``NEAR_DUPLICATE_SIMILARITY_THRESHOLD``（0.97 单源常量）
  → 近重复候选；
- **可选 LLM 确认**：仅冲突候选且 ``NEUROVA_MEMORY_RECONCILE_LLM`` 开启（默认关）
  且调用方提供 ``llm_fn`` 时做全文确认（JSON ``{"same": bool}``）；确认/拒绝都记
  trace 与审计；异常按拒绝处理（fail-closed，不自动合并）；
- **证据迁移**：合并时 evidenceIds 并集去重、proofCount 合并、basedOn/member_schemas
  迁移、历史 pattern 追加（有界）；被合并方不物理删除，写
  ``supersededBy/mergedInto``，合并方写 ``merged_from/supersedes``，并各落一条
  版本快照（复用 ``observation_contract.recordConsolidatedObservation``）；
- **总开关**：``NEUROVA_MEMORY_RECONCILE`` 默认 on（显式 0/false/off/no/disabled 关闭，
  关闭时对账零动作）。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from neurova.core.content_identity import normalized_key
from neurova.core.logger import get_logger
from neurova.knowledge.identity.similarity_fusion import Levenshtein

logger = get_logger(__name__)

#: 对账总开关（默认 on；显式假值关闭）
RECONCILE_ENV = "NEUROVA_MEMORY_RECONCILE"

#: 可选 LLM 全文确认开关（默认 off；确定性优先）
RECONCILE_LLM_ENV = "NEUROVA_MEMORY_RECONCILE_LLM"

#: 近重复相似度阈值（归一化文本编辑相似度；单源常量）
NEAR_DUPLICATE_SIMILARITY_THRESHOLD = 0.97

#: 合并后历史 pattern 保留上限
RECONCILE_HISTORY_CAP = 50

_FALSY_VALUES = frozenset({"0", "false", "off", "no", "disabled"})
_TRUTHY_VALUES = frozenset({"1", "true", "on", "yes"})
_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def memoryReconcileEnabled() -> bool:
    """近重复对账总开关：未设置默认 on。"""
    raw = os.environ.get(RECONCILE_ENV)
    if raw is None:
        return True
    return str(raw).strip().lower() not in _FALSY_VALUES


def memoryReconcileLlmEnabled() -> bool:
    """可选 LLM 确认开关：未设置/假值默认 off（确定性优先）。"""
    raw = os.environ.get(RECONCILE_LLM_ENV)
    if raw is None:
        return False
    return str(raw).strip().lower() in _TRUTHY_VALUES


def _nowIso(now: Any = None) -> str:
    if isinstance(now, datetime):
        moment = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat(timespec="seconds")
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _uniqueStrings(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for value in values or []:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _evidenceOf(meta: Dict[str, Any]) -> List[str]:
    raw = meta.get("evidenceIds") if "evidenceIds" in meta else meta.get("evidence")
    return _uniqueStrings(raw if isinstance(raw, (list, tuple)) else [])


def _patternOf(entity: Any) -> str:
    meta = getattr(entity, "metadata", None) or {}
    return str(meta.get("pattern") or getattr(entity, "name", "") or "").strip()


def textSimilarity(left: str, right: str) -> float:
    """归一化文本编辑相似度（0..1）；归一化键复用 content_identity 单源。"""
    normLeft = normalized_key(left)
    normRight = normalized_key(right)
    if not normLeft or not normRight:
        return 0.0
    return float(Levenshtein.similarity(normLeft, normRight))


def _observationEntities(graph: Any, scope: Tuple[str, str, str, str]) -> List[Any]:
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        OBSERVATION_ENTITY_TYPES,
    )

    if graph is None:
        return []
    target = normalizeScope(scope)
    lister = getattr(graph, "entitiesInScope", None)
    try:
        rows = lister(target) if callable(lister) else list(
            (getattr(graph, "entities", None) or {}).values()
        )
    except Exception:  # noqa: BLE001
        rows = list((getattr(graph, "entities", None) or {}).values())
    out = []
    for entity in rows or []:
        if str(getattr(entity, "entity_type", "") or "") not in OBSERVATION_ENTITY_TYPES:
            continue
        meta = getattr(entity, "metadata", None)
        if not isinstance(meta, dict):
            continue
        try:
            if normalizeScope(getattr(entity, "scope", None)) != target:
                continue
        except Exception:  # noqa: BLE001
            continue
        if meta.get("supersededBy") or meta.get("mergedInto"):
            continue
        if not _evidenceOf(meta):
            continue
        out.append(entity)
    out.sort(key=lambda entity: str(getattr(entity, "id", "") or ""))
    return out


def _auditReconcile(action: str, *, scope: Iterable[Any], details: Dict[str, Any]) -> None:
    """对账审计（仓内审计单源；失败只留错误日志，不阻断合并）。"""
    try:
        from neurova.security.audit_logger import (
            AuditEventType,
            AuditSeverity,
            log_audit,
        )

        ok = log_audit(
            AuditEventType.SYSTEM_EVENT,
            AuditSeverity.LOW,
            user_id="",
            action=action,
            details={"scope": list(scope), **details},
            resource_type="memory",
        )
        if not ok:
            logger.error("近重复对账审计未落库（action=%s）——须人工复核", action)
    except Exception as exc:  # noqa: BLE001 - 审计失败不阻断对账
        logger.warning("近重复对账审计异常（action=%s）：%s", action, exc)


def _pickWinner(left: Any, right: Any) -> Tuple[Any, Any]:
    """确定性择胜：优先新鲜（非 stale/invalid）、证据/证明数多、id 字典序小。"""
    def _key(entity: Any):
        meta = getattr(entity, "metadata", None) or {}
        evidence = _evidenceOf(meta)
        try:
            proofCount = int(meta.get("proofCount") or len(evidence))
        except (TypeError, ValueError):
            proofCount = len(evidence)
        staleFlag = 1 if (meta.get("stale") or meta.get("invalid")) else 0
        return (staleFlag, -proofCount, -len(evidence), str(getattr(entity, "id", "") or ""))

    if _key(left) <= _key(right):
        return left, right
    return right, left


def _llmConfirmSame(
    leftPattern: str, rightPattern: str, llm_fn: Callable[[str], str],
    *, scope: Any = None,
) -> Optional[bool]:
    """可选 LLM 全文确认：走 HS-24 askBool（仅严格 {"same": bool} 采纳，否则 None）。"""
    from neurova.cognitive_layers.memory_layer.decision_engine import askBool

    prompt = (
        "下面两条巩固产物是否表达同一事实（仅措辞或格式不同）？"
        '只输出严格 JSON：{"same": true} 或 {"same": false}\n'
        f"A: {leftPattern}\nB: {rightPattern}"
    )
    outcome = askBool(
        "两条巩固产物是否表达同一事实？", scope=scope, default=False,
        adapterMode="llm", llmFn=llm_fn, promptOverride=prompt,
        responseKey="same", model="reconcile_llm_confirm", useCache=False,
    )
    if outcome.get("fallback"):
        logger.warning(
            "近重复 LLM 确认失败（按拒绝处理）: %s", outcome.get("reason")
        )
        return None
    value = outcome.get("value")
    return value if isinstance(value, bool) else None


def _mergePair(
    graph: Any,
    winner: Any,
    loser: Any,
    *,
    scope: Iterable[Any],
    similarity: float,
    basis: str,
    nowIso: str,
    manager: Any = None,
    version_control: Any = None,
) -> Optional[Dict[str, Any]]:
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        ObservationContractError,
        contractObservationMetadata,
        recordConsolidatedObservation,
    )

    winnerMeta = getattr(winner, "metadata", None)
    loserMeta = getattr(loser, "metadata", None)
    if not isinstance(winnerMeta, dict) or not isinstance(loserMeta, dict):
        return None
    winnerId = str(getattr(winner, "id", "") or "")
    loserId = str(getattr(loser, "id", "") or "")
    if not winnerId or not loserId or winnerId == loserId:
        return None
    winnerEvidence = _evidenceOf(winnerMeta)
    loserEvidence = _evidenceOf(loserMeta)
    unionEvidence = _uniqueStrings(winnerEvidence + loserEvidence)
    if not unionEvidence:
        return None
    overlap = len(set(winnerEvidence) & set(loserEvidence))
    try:
        winnerProof = int(winnerMeta.get("proofCount") or len(winnerEvidence))
        loserProof = int(loserMeta.get("proofCount") or len(loserEvidence))
    except (TypeError, ValueError):
        winnerProof, loserProof = len(winnerEvidence), len(loserEvidence)
    mergedProof = max(len(unionEvidence), winnerProof + loserProof - overlap)

    newWinner = dict(winnerMeta)
    newLoser = dict(loserMeta)
    newWinner["evidence"] = unionEvidence
    newWinner["proofCount"] = mergedProof
    newWinner.pop("evidenceIds", None)
    winnerMembers = _uniqueStrings(newWinner.get("member_schemas") or [])
    loserMembers = _uniqueStrings(newLoser.get("member_schemas") or [])
    if winnerMembers or loserMembers:
        newWinner["member_schemas"] = _uniqueStrings(winnerMembers + loserMembers)
    # basedOn 由契约按 member_schemas / evidence 重算，避免保留旧合并前 basedOn
    newWinner.pop("basedOn", None)
    winnerPattern = _patternOf(winner)
    loserPattern = _patternOf(loser)
    history = list(newWinner.get("history") or [])
    if loserPattern and loserPattern != winnerPattern and loserPattern not in history:
        history.append(loserPattern)
    newWinner["history"] = history[-RECONCILE_HISTORY_CAP:]
    newWinner["merged_from"] = _uniqueStrings(
        list(newWinner.get("merged_from") or [])
        + [loserId]
        + list(newLoser.get("merged_from") or [])
    )
    newWinner["supersedes"] = _uniqueStrings(
        list(newWinner.get("supersedes") or []) + [loserId]
    )
    newWinner["reconciledAt"] = nowIso
    newWinner["reconcileBasis"] = basis
    newWinner["reconcileSimilarity"] = round(float(similarity), 6)
    newLoser["supersededBy"] = winnerId
    newLoser["mergedInto"] = winnerId
    newLoser["mergedAt"] = nowIso
    newLoser["mergedBasis"] = basis
    newLoser["mergedSimilarity"] = round(float(similarity), 6)
    try:
        stampedWinner = contractObservationMetadata(
            newWinner, scope=getattr(winner, "scope", None) or scope,
        )
        stampedLoser = contractObservationMetadata(
            newLoser, scope=getattr(loser, "scope", None) or scope,
        )
    except ObservationContractError as exc:
        logger.warning("近重复合并被契约拒绝（跳过）: %s", exc)
        return None
    winnerMeta.clear()
    winnerMeta.update(stampedWinner)
    loserMeta.clear()
    loserMeta.update(stampedLoser)
    try:
        recordConsolidatedObservation(
            winner,
            manager=manager,
            version_control=version_control,
            description=f"near_duplicate_reconcile:merge:{loserId}",
            author="near_duplicate_reconcile",
        )
        recordConsolidatedObservation(
            loser,
            manager=manager,
            version_control=version_control,
            description=f"near_duplicate_reconcile:merged_into:{winnerId}",
            author="near_duplicate_reconcile",
        )
    except Exception as exc:  # noqa: BLE001 - 快照失败不阻断合并落图
        logger.warning("近重复合并版本快照失败（不阻断）: %s", exc)
    try:
        graph.add_entity(winner)
        graph.add_entity(loser)
    except Exception as exc:  # noqa: BLE001 - 落图失败留告警
        logger.warning("近重复合并落图失败: %s", exc)
    pairInfo = {
        "winnerId": winnerId,
        "loserId": loserId,
        "similarity": round(float(similarity), 6),
        "basis": basis,
        "evidenceCount": len(unionEvidence),
        "proofCount": mergedProof,
    }
    _auditReconcile("memory_near_duplicate_merge", scope=scope, details=pairInfo)
    return pairInfo


def reconcileNearDuplicateObservations(
    graph: Any,
    scope: Iterable[Any],
    *,
    manager: Any = None,
    llm_fn: Optional[Callable[[str], str]] = None,
    version_control: Any = None,
    now: Any = None,
) -> Dict[str, Any]:
    """同作用域观察态产物的近重复对账（确定性优先；可选 LLM 确认默认关）。

    返回如实计数：enabled/checked/candidates/merged/mergedPairs/conflicts/
    llm_confirmed/llm_rejected。
    """
    counts: Dict[str, Any] = {
        "enabled": memoryReconcileEnabled(),
        "checked": 0,
        "candidates": 0,
        "merged": 0,
        "mergedPairs": [],
        "conflicts": [],
        "llm_confirmed": 0,
        "llm_rejected": 0,
    }
    if not counts["enabled"] or graph is None:
        return counts
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
    from neurova.cognitive_layers.memory_layer.conflict import judgeClauseConflict

    try:
        normalizedScope = normalizeScope(scope)
    except ValueError:
        return counts
    nowIso = _nowIso(now)
    entities = _observationEntities(graph, normalizedScope)
    mergedIds: set = set()

    for idx, first in enumerate(entities):
        if first.id in mergedIds:
            continue
        current = first
        for j in range(idx + 1, len(entities)):
            other = entities[j]
            if other.id in mergedIds:
                continue
            if str(getattr(current, "entity_type", "")) != str(getattr(other, "entity_type", "")):
                continue
            currentPattern = _patternOf(current)
            otherPattern = _patternOf(other)
            if not currentPattern or not otherPattern:
                continue
            counts["checked"] += 1
            similarity = textSimilarity(currentPattern, otherPattern)
            conflict = judgeClauseConflict(currentPattern, otherPattern)
            if conflict is not None:
                conflictInfo = {
                    "leftId": str(getattr(current, "id", "") or ""),
                    "rightId": str(getattr(other, "id", "") or ""),
                    "kind": str(conflict[0]),
                    "similarity": round(similarity, 6),
                    "basis": str(conflict[3]) if len(conflict) > 3 else "",
                }
                counts["candidates"] += 1
                if memoryReconcileLlmEnabled() and callable(llm_fn):
                    confirmed = _llmConfirmSame(
                        currentPattern, otherPattern, llm_fn, scope=normalizedScope,
                    )
                    conflictInfo["llmDecision"] = (
                        "confirm" if confirmed is True else "reject"
                    )
                    if confirmed is True:
                        counts["llm_confirmed"] += 1
                        _auditReconcile(
                            "memory_near_duplicate_llm_confirm",
                            scope=normalizedScope, details=conflictInfo,
                        )
                    else:
                        counts["llm_rejected"] += 1
                        _auditReconcile(
                            "memory_near_duplicate_llm_reject",
                            scope=normalizedScope, details=conflictInfo,
                        )
                else:
                    confirmed = False
                if confirmed is True:
                    winner, loser = _pickWinner(current, other)
                    mergedInfo = _mergePair(
                        graph, winner, loser,
                        scope=normalizedScope,
                        similarity=similarity,
                        basis="conflict_llm_confirm",
                        nowIso=nowIso,
                        manager=manager,
                        version_control=version_control,
                    )
                    if mergedInfo is not None:
                        counts["merged"] += 1
                        counts["mergedPairs"].append(mergedInfo)
                        mergedIds.add(str(getattr(loser, "id", "") or ""))
                        if winner.id != current.id:
                            current = winner
                        continue
                counts["conflicts"].append(conflictInfo)
                _auditReconcile(
                    "memory_near_duplicate_conflict",
                    scope=normalizedScope, details=conflictInfo,
                )
                continue
            if similarity < NEAR_DUPLICATE_SIMILARITY_THRESHOLD:
                continue
            counts["candidates"] += 1
            winner, loser = _pickWinner(current, other)
            mergedInfo = _mergePair(
                graph, winner, loser,
                scope=normalizedScope,
                similarity=similarity,
                basis="near_duplicate",
                nowIso=nowIso,
                manager=manager,
                version_control=version_control,
            )
            if mergedInfo is None:
                continue
            counts["merged"] += 1
            counts["mergedPairs"].append(mergedInfo)
            mergedIds.add(str(getattr(loser, "id", "") or ""))
            if winner.id != current.id:
                current = winner
    return counts


def reconcileAllObservationScopes(
    graph: Any,
    *,
    manager: Any = None,
    llm_fn: Optional[Callable[[str], str]] = None,
    version_control: Any = None,
    now: Any = None,
) -> Dict[str, Any]:
    """按作用域逐个对账（跨作用域绝不互并）；汇总各作用域计数。"""
    totals: Dict[str, Any] = {
        "enabled": memoryReconcileEnabled(),
        "checked": 0,
        "candidates": 0,
        "merged": 0,
        "mergedPairs": [],
        "conflicts": [],
        "llm_confirmed": 0,
        "llm_rejected": 0,
        "scopes": [],
    }
    if not totals["enabled"] or graph is None:
        return totals
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        OBSERVATION_ENTITY_TYPES,
    )

    scopes: set = set()
    for entity in (getattr(graph, "entities", None) or {}).values():
        if str(getattr(entity, "entity_type", "") or "") not in OBSERVATION_ENTITY_TYPES:
            continue
        try:
            scopes.add(normalizeScope(getattr(entity, "scope", None)))
        except ValueError:
            continue
    for normalizedScope in sorted(scopes):
        part = reconcileNearDuplicateObservations(
            graph, normalizedScope,
            manager=manager, llm_fn=llm_fn,
            version_control=version_control, now=now,
        )
        totals["scopes"].append(list(normalizedScope))
        for key in ("checked", "candidates", "merged", "llm_confirmed", "llm_rejected"):
            totals[key] += int(part.get(key) or 0)
        totals["mergedPairs"].extend(part.get("mergedPairs") or [])
        totals["conflicts"].extend(part.get("conflicts") or [])
    return totals
