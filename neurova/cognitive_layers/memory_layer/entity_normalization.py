# -*- coding: utf-8 -*-
"""依赖图实体归一：同作用域内确定性别名/共现合并。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from neurova.knowledge.identity.similarity_fusion import JaroWinkler, Levenshtein

ScopeTuple = Tuple[str, str, str, str]

DEFAULT_SCOPE: ScopeTuple = ("default", "default", "default", "direct")
NON_FUZZY_ENTITY_TYPES = frozenset({
    "label", "schema", "core_schema", "intention", "date", "time", "number", "url",
})
MERGE_THRESHOLD = 0.6
_IDENTITY_KEYS = ("person_id", "agent_id", "tenant_id", "project_id", "entity_id")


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


def identityConflict(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    for key in _IDENTITY_KEYS:
        leftValues = _metadataValues(left, (key,))
        rightValues = _metadataValues(right, (key,))
        if leftValues and rightValues and leftValues.isdisjoint(rightValues):
            return True
    return False


def _createdAt(entity: Any) -> float:
    value = getattr(entity, "created_at", None)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return datetime.now(timezone.utc).timestamp()


def _aliasNames(entity: Any) -> set:
    metadata = getattr(entity, "metadata", None) or {}
    aliases = metadata.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    return {normalizeName(alias) for alias in aliases if normalizeName(alias)}


def hasAliasShape(incomingName: str, existingName: str) -> bool:
    return (len(incomingName) == 2 and len(existingName) >= 2
            and incomingName[0] in "小老阿" and incomingName[1] == existingName[0])


def normalizationScore(incoming: Any, existing: Any) -> float:
    """只按显式身份、登记别名或同名归一；共现与时间仅用于候选召回。"""
    incomingName = normalizeName(getattr(incoming, "name", ""))
    existingName = normalizeName(getattr(existing, "name", ""))
    if not incomingName or not existingName:
        return 0.0
    if identityConflict(getattr(incoming, "metadata", {}) or {},
                        getattr(existing, "metadata", {}) or {}):
        return 0.0
    incoming_metadata = getattr(incoming, "metadata", {}) or {}
    existing_metadata = getattr(existing, "metadata", {}) or {}
    if _metadataValues(incoming_metadata, ("person_id",)) & _metadataValues(existing_metadata, ("person_id",)):
        return 1.0
    if incomingName == existingName:
        return 1.0
    if incomingName in _aliasNames(existing) or existingName in _aliasNames(incoming):
        return 1.0
    if getattr(incoming, "entity_type", "") in NON_FUZZY_ENTITY_TYPES:
        return 0.0
    if incomingName in existingName or existingName in incomingName:
        return 0.0
    if hasAliasShape(incomingName, existingName) or hasAliasShape(existingName, incomingName):
        return 1.0
    if getattr(incoming, "entity_type", "") == "person":
        return 0.0

    return (
        Levenshtein.similarity(incomingName, existingName)
        + JaroWinkler.similarity(incomingName, existingName)
    ) / 2.0


def chooseCanonical(incoming: Any, candidates: Iterable[Any]) -> Optional[Any]:
    scored = [
        (normalizationScore(incoming, candidate), candidate)
        for candidate in candidates
        if getattr(candidate, "entity_type", "") == getattr(incoming, "entity_type", "")
    ]
    scored = [(score, candidate) for score, candidate in scored if score >= MERGE_THRESHOLD]
    if not scored:
        return None
    return max(scored, key=lambda row: (row[0], -_createdAt(row[1]), str(row[1].id)))[1]


def mergedMetadata(existing: Any, incoming: Any) -> Dict[str, Any]:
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
    return metadata
