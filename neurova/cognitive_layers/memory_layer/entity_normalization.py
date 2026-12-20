# -*- coding: utf-8 -*-
"""HS-11 依赖图实体归一：同作用域内强信号 + 复合评分（共现 + 时间邻近 + 归一编辑距离）。

边界与硬门（零例外）：
- 只作用于同四元作用域（agent/neuser/user/chat_scope）的新写入实体，不回写历史；
- 不同 entity_type、非模糊类型（label/schema/core_schema/intention/date/time/number/url）、
  identity 冲突或 subject_key 冲突一律硬门拒绝（0.0）；
- 人名（person）禁止仅凭子串包含（如 张三 vs 张三丰）或短人名模糊匹配合并；
- 开关 ``NEUROVA_MEMORY_ENTITY_SCORE`` 默认 on，显式 0/off/false/no/disabled 回退旧规则；
- 每次归一决策返回可审计信号分解（normalizationAudit），供读面查询。
"""
from __future__ import annotations

import math
import os
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from neurova.knowledge.identity.similarity_fusion import JaroWinkler, Levenshtein

ScopeTuple = Tuple[str, str, str, str]

DEFAULT_SCOPE: ScopeTuple = ("default", "default", "default", "direct")
NON_FUZZY_ENTITY_TYPES = frozenset({
    "label", "schema", "core_schema", "intention", "date", "time", "number", "url",
})

#: 复合评分灰度开关（默认 on；显式 0/off/false/no/disabled 回退旧规则）
ENTITY_SCORE_ENV = "NEUROVA_MEMORY_ENTITY_SCORE"

#: 单源保守合并阈值与信号权重（权重和 = 1.0）
MERGE_THRESHOLD = 0.78
MIN_TEXT_SIMILARITY_FLOOR = 0.55
WEIGHT_TEXT = 0.55
WEIGHT_COOCCURRENCE = 0.25
WEIGHT_TEMPORAL = 0.20

#: 时间邻近衰减参数（1h 内满分 1.0；24h 尺度指数衰减；超过 7 天归 0）
TEMPORAL_FULL_SCORE_SECONDS = 3600.0
TEMPORAL_DECAY_SECONDS = 86400.0
TEMPORAL_MAX_WINDOW_SECONDS = 7 * 86400.0

_IDENTITY_KEYS = ("person_id", "agent_id", "tenant_id", "project_id", "entity_id")
_SESSION_KEYS = ("session_id", "turn_id")
_PUNCT_RE = re.compile(r"[\s\-_·•.,，。:：;；/\\()（）\[\]【】'\"“”‘’]+")
_MAX_AUDIT_CANDIDATES = 5


def entityScoringEnabled() -> bool:
    """实体归一复合评分开关：默认 on；显式 0/off/false/no/disabled 关闭回退旧规则。"""
    raw = (os.environ.get(ENTITY_SCORE_ENV) or "1").strip().lower()
    return raw not in ("0", "off", "false", "no", "disabled")


def normalizeScope(scope: Optional[Iterable[str]]) -> ScopeTuple:
    values = [str(value or "").strip() for value in (scope or DEFAULT_SCOPE)]
    if len(values) == 3:
        values.append("direct")
    if len(values) != 4 or not all(values):
        raise ValueError(f"依赖图作用域必须含 agent/neuser/user/chat_scope 四元组: {values!r}")
    return tuple(values)  # type: ignore[return-value]


def graphScope(agentId: str, neuserId: str, userId: str, metadata=None) -> ScopeTuple:
    from neurova.collaboration.memory_scope import scope_tag_for_turn, turnScopeContext

    metadata = metadata or {}
    turn = turnScopeContext(metadata, str(metadata.get("session_id") or ""))
    chat_scope = scope_tag_for_turn(**turn)
    return normalizeScope((agentId or "default", neuserId or "default", userId or "default", chat_scope))


def normalizeName(name: str) -> str:
    return "".join(str(name or "").casefold().split())


def normalizeTextForSimilarity(name: str) -> str:
    """NFKC 归一 + 小写 + 去常见标点/连接符与空白（供编辑距离与词元相似度共用）。"""
    folded = unicodedata.normalize("NFKC", str(name or "")).casefold()
    return _PUNCT_RE.sub("", folded)


def _metadataValues(metadata: Dict[str, Any], keys: Iterable[str]) -> set:
    values = set()
    for key in keys:
        raw = metadata.get(key)
        if isinstance(raw, (list, tuple, set)):
            values.update(str(item).strip() for item in raw if str(item).strip())
        elif raw is not None and str(raw).strip():
            values.add(str(raw).strip())
    return values


def evidenceKeys(metadata: Dict[str, Any]) -> set:
    return _metadataValues(metadata or {}, ("memory_id", "memory_ids", "evidence", "source_memory_ids"))


def sessionKeys(metadata: Dict[str, Any]) -> set:
    return _metadataValues(metadata or {}, _SESSION_KEYS)


def identityConflict(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    for key in _IDENTITY_KEYS:
        leftValues = _metadataValues(left, (key,))
        rightValues = _metadataValues(right, (key,))
        if leftValues and rightValues and leftValues.isdisjoint(rightValues):
            return True
    return False


def _subjectKeyConflict(incoming: Any, existing: Any) -> bool:
    left = str(getattr(incoming, "subject_key", "") or "").strip()
    right = str(getattr(existing, "subject_key", "") or "").strip()
    return bool(left and right and left != right)


def _parseTimestamp(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        return ts if ts > 0 else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _eventTimestamp(entity: Any) -> Optional[float]:
    metadata = getattr(entity, "metadata", None) or {}
    for key in ("occurred_at", "occurredAt", "event_time"):
        parsed = _parseTimestamp(metadata.get(key))
        if parsed is not None:
            return parsed
    return _parseTimestamp(getattr(entity, "created_at", None))


def _createdAt(entity: Any) -> float:
    parsed = _parseTimestamp(getattr(entity, "created_at", None))
    return parsed if parsed is not None else datetime.now(timezone.utc).timestamp()


def _aliasNames(entity: Any) -> set:
    metadata = getattr(entity, "metadata", None) or {}
    aliases = metadata.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    return {normalizeName(alias) for alias in aliases if normalizeName(alias)}


def hasAliasShape(incomingName: str, existingName: str) -> bool:
    return (len(incomingName) == 2 and len(existingName) >= 2
            and incomingName[0] in "小老阿" and incomingName[1] == existingName[0])


def cooccurrenceScore(
    incoming: Any,
    existing: Any,
    *,
    sharedNeighbors: Optional[Set[str]] = None,
) -> Tuple[float, str]:
    """共现分：同记忆/证据(1.0) > 同会话/轮次(0.85) > 同作用域共享邻居(0.75) > 无(0.0)。"""
    inMeta = getattr(incoming, "metadata", None) or {}
    exMeta = getattr(existing, "metadata", None) or {}
    if evidenceKeys(inMeta) & evidenceKeys(exMeta):
        return 1.0, "same_memory"
    if sessionKeys(inMeta) & sessionKeys(exMeta):
        return 0.85, "same_session"
    if sharedNeighbors:
        return 0.75, "shared_neighbors"
    return 0.0, "none"


def temporalProximityScore(incoming: Any, existing: Any) -> float:
    """时间邻近分：1 小时内 1.0，24h 尺度指数衰减，超 7 天归 0；缺时间戳不白给分。"""
    tIn = _eventTimestamp(incoming)
    tEx = _eventTimestamp(existing)
    if tIn is None or tEx is None:
        return 0.0
    delta = abs(tIn - tEx)
    if delta <= TEMPORAL_FULL_SCORE_SECONDS:
        return 1.0
    if delta > TEMPORAL_MAX_WINDOW_SECONDS:
        return 0.0
    return round(math.exp(-delta / TEMPORAL_DECAY_SECONDS), 4)


def textEditSimilarity(
    incomingName: str,
    existingName: str,
    *,
    entityType: str = "",
) -> Tuple[float, str]:
    """归一文本编辑距离相似度（带人名子串/短人名防过合并硬门）。"""
    normIn = normalizeTextForSimilarity(incomingName)
    normEx = normalizeTextForSimilarity(existingName)
    if not normIn or not normEx:
        return 0.0, "empty_name"
    if entityType == "person":
        if normIn in normEx or normEx in normIn:
            return 0.0, "person_substring_guard"
        # 短人名（≤3 字）非显式 alias/小X 禁止模糊合并（防 李雷/韩雷、张伟/张强 过合并）
        if min(len(normIn), len(normEx)) <= 3:
            return 0.0, "person_short_name_guard"
    lev = float(Levenshtein.similarity(normIn, normEx))
    jw = float(JaroWinkler.similarity(normIn, normEx))
    return round((lev + jw) / 2.0, 4), ""


def _hardGateReason(incoming: Any, existing: Any) -> str:
    inType = str(getattr(incoming, "entity_type", "") or "")
    exType = str(getattr(existing, "entity_type", "") or "")
    if not inType or inType != exType:
        return "type_mismatch"
    inMeta = getattr(incoming, "metadata", None) or {}
    exMeta = getattr(existing, "metadata", None) or {}
    if identityConflict(inMeta, exMeta):
        return "identity_conflict"
    if _subjectKeyConflict(incoming, existing):
        return "subject_key_conflict"
    return ""


def scoreNormalizationPair(
    incoming: Any,
    existing: Any,
    *,
    sharedNeighbors: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """单源实体归一评分：硬门 → 强信号 → 复合评分（文本 + 共现 + 时间邻近）。"""
    inName = normalizeName(getattr(incoming, "name", ""))
    exName = normalizeName(getattr(existing, "name", ""))
    inMeta = getattr(incoming, "metadata", None) or {}
    exMeta = getattr(existing, "metadata", None) or {}
    inType = str(getattr(incoming, "entity_type", "") or "")

    def _pack(score: float, signalType: str, *, textSim: float = 0.0,
              coocc: float = 0.0, cooccKind: str = "none",
              temp: float = 0.0, hardGate: str = "") -> Dict[str, Any]:
        return {
            "score": round(float(score), 4),
            "signalType": signalType,
            "textSimilarity": round(float(textSim), 4),
            "cooccurrence": round(float(coocc), 4),
            "cooccurrenceKind": cooccKind,
            "temporalProximity": round(float(temp), 4),
            "compositeScore": round(float(score), 4) if signalType == "composite" else 0.0,
            "hardGate": hardGate,
        }

    gate = _hardGateReason(incoming, existing)
    if gate:
        return _pack(0.0, "none", hardGate=gate)
    if not inName or not exName:
        return _pack(0.0, "none", hardGate="empty_name")

    # 强信号（不受复合评分开关影响）
    if _metadataValues(inMeta, ("person_id",)) & _metadataValues(exMeta, ("person_id",)):
        return _pack(1.0, "explicit_person_id", textSim=1.0)
    if inName == exName:
        return _pack(1.0, "exact_name", textSim=1.0)
    if inName in _aliasNames(existing) or exName in _aliasNames(incoming):
        return _pack(1.0, "explicit_alias", textSim=1.0)
    if inType in NON_FUZZY_ENTITY_TYPES:
        return _pack(0.0, "none", hardGate="non_fuzzy_type")
    if hasAliasShape(inName, exName) or hasAliasShape(exName, inName):
        return _pack(1.0, "alias_shape", textSim=1.0)

    # 开关关闭时回退旧规则（保守文本，无复合共现/时间加权）
    if not entityScoringEnabled():
        if inName in exName or exName in inName:
            return _pack(0.0, "none", hardGate="substring_guard")
        if inType == "person":
            return _pack(0.0, "none", hardGate="person_guard")
        rawSim = (
            float(Levenshtein.similarity(inName, exName))
            + float(JaroWinkler.similarity(inName, exName))
        ) / 2.0
        return _pack(rawSim, "legacy_text", textSim=rawSim)

    textSim, textGate = textEditSimilarity(inName, exName, entityType=inType)
    if textGate:
        return _pack(0.0, "none", hardGate=textGate)
    if not entityScoringEnabled():
        return _pack(textSim, "composite", textSim=textSim)

    coocc, cooccKind = cooccurrenceScore(incoming, existing, sharedNeighbors=sharedNeighbors)
    temp = temporalProximityScore(incoming, existing)
    if textSim < MIN_TEXT_SIMILARITY_FLOOR:
        return _pack(
            0.0, "none",
            textSim=textSim, coocc=coocc, cooccKind=cooccKind, temp=temp,
            hardGate="below_text_floor",
        )
    composite = WEIGHT_TEXT * textSim + WEIGHT_COOCCURRENCE * coocc + WEIGHT_TEMPORAL * temp
    return _pack(
        composite, "composite",
        textSim=textSim, coocc=coocc, cooccKind=cooccKind, temp=temp,
    )


def normalizationScore(
    incoming: Any,
    existing: Any,
    *,
    sharedNeighbors: Optional[Set[str]] = None,
) -> float:
    """单源实体归一得分（委托 scoreNormalizationPair，保持旧调用签名兼容）。"""
    return float(scoreNormalizationPair(
        incoming, existing, sharedNeighbors=sharedNeighbors,
    )["score"])


def evaluateNormalizationDecision(
    incoming: Any,
    candidates: Iterable[Any],
    *,
    neighborMap: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Any]:
    """评估同作用域全部候选并产出可审计归一决策（唯一裁决入口）。"""
    enabled = entityScoringEnabled()
    incomingId = str(getattr(incoming, "id", "") or "")
    incomingType = str(getattr(incoming, "entity_type", "") or "")
    incomingNeighbors = (neighborMap or {}).get(incomingId, set())

    scored: List[Tuple[float, Any, Dict[str, Any]]] = []
    for candidate in candidates:
        if getattr(candidate, "entity_type", "") != incomingType:
            continue
        candId = str(getattr(candidate, "id", "") or "")
        shared = (incomingNeighbors & (neighborMap or {}).get(candId, set())) if neighborMap else None
        pair = scoreNormalizationPair(incoming, candidate, sharedNeighbors=shared)
        scored.append((pair["score"], candidate, pair))

    eligible = [(score, cand, pair) for score, cand, pair in scored if score >= MERGE_THRESHOLD]
    evaluatedSummary = [
        {
            "candidateId": str(getattr(cand, "id", "") or ""),
            "candidateName": str(getattr(cand, "name", "") or ""),
            "score": pair["score"],
            "signalType": pair["signalType"],
            "hardGate": pair["hardGate"],
        }
        for _, cand, pair in sorted(scored, key=lambda row: (-row[0], str(row[1].id)))[:_MAX_AUDIT_CANDIDATES]
    ]

    if not eligible:
        return {
            "action": "create",
            "enabled": enabled,
            "threshold": MERGE_THRESHOLD,
            "canonicalId": incomingId,
            "canonicalName": str(getattr(incoming, "name", "") or ""),
            "score": 0.0,
            "signals": {
                "signalType": "none",
                "textSimilarity": 0.0,
                "cooccurrence": 0.0,
                "cooccurrenceKind": "none",
                "temporalProximity": 0.0,
                "compositeScore": 0.0,
                "hardGate": "",
            },
            "candidateCount": len(scored),
            "evaluated": evaluatedSummary,
        }

    bestScore, bestCandidate, bestPair = max(
        eligible,
        key=lambda row: (row[0], -_createdAt(row[1]), str(row[1].id)),
    )
    return {
        "action": "merge",
        "enabled": enabled,
        "threshold": MERGE_THRESHOLD,
        "canonicalId": str(getattr(bestCandidate, "id", "") or ""),
        "canonicalName": str(getattr(bestCandidate, "name", "") or ""),
        "score": bestScore,
        "signals": {
            "signalType": bestPair["signalType"],
            "textSimilarity": bestPair["textSimilarity"],
            "cooccurrence": bestPair["cooccurrence"],
            "cooccurrenceKind": bestPair["cooccurrenceKind"],
            "temporalProximity": bestPair["temporalProximity"],
            "compositeScore": bestPair["compositeScore"],
            "hardGate": bestPair["hardGate"],
        },
        "candidateCount": len(scored),
        "evaluated": evaluatedSummary,
    }


def chooseCanonical(
    incoming: Any,
    candidates: Iterable[Any],
    *,
    neighborMap: Optional[Dict[str, Set[str]]] = None,
) -> Optional[Any]:
    candidateList = list(candidates)
    byId = {str(getattr(cand, "id", "") or ""): cand for cand in candidateList}
    decision = evaluateNormalizationDecision(incoming, candidateList, neighborMap=neighborMap)
    if decision["action"] != "merge":
        return None
    return byId.get(decision["canonicalId"])


def _auditRecord(decision: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(decision, dict):
        return None
    return {
        "action": decision["action"],
        "enabled": decision["enabled"],
        "threshold": decision["threshold"],
        "score": decision["score"],
        "signals": dict(decision.get("signals") or {}),
        "candidateCount": decision.get("candidateCount", 0),
        "canonicalId": decision.get("canonicalId", ""),
    }


def mergedMetadata(
    existing: Any,
    incoming: Any,
    *,
    decision: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    metadata = dict(getattr(existing, "metadata", None) or {})
    incomingMetadata = dict(getattr(incoming, "metadata", None) or {})
    aliases = _aliasNames(existing) | _aliasNames(incoming)
    aliases.add(normalizeName(getattr(existing, "name", "")))
    aliases.add(normalizeName(getattr(incoming, "name", "")))
    aliases.discard("")
    metadata["aliases"] = sorted(aliases)
    evidence = evidenceKeys(metadata) | evidenceKeys(incomingMetadata)
    if evidence:
        metadata["evidence"] = sorted(evidence)
    mergedFrom = list(metadata.get("merged_from") or [])
    incomingId = str(getattr(incoming, "id", "") or "")
    if incomingId and incomingId != str(getattr(existing, "id", "") or "") and incomingId not in mergedFrom:
        mergedFrom.append(incomingId)
    if mergedFrom:
        metadata["merged_from"] = mergedFrom
    for key, value in incomingMetadata.items():
        if key not in metadata:
            metadata[key] = value
    audit = _auditRecord(decision)
    if audit is not None:
        metadata["normalizationAudit"] = audit
    return metadata


def attachCreateAudit(entity: Any, decision: Optional[Dict[str, Any]]) -> None:
    """新建实体时附加可审计归一决策摘要到 metadata.normalizationAudit。"""
    audit = _auditRecord(decision)
    if audit is None:
        return
    metadata = dict(getattr(entity, "metadata", None) or {})
    metadata["normalizationAudit"] = audit
    entity.metadata = metadata
