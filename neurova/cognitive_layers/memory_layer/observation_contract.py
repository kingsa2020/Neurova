# -*- coding: utf-8 -*-
"""观察态统一契约（HS-05）——归纳/合并产物的元数据单源、版本快照与读面视图。

背景：归纳产物（依赖图实体）有两个写入点各自手写 metadata——
- schema 实体（``sleep_induction._makeSchemaEntity``）：evidence / induced_at / scope；
- core_schema 实体（``sleep_induction._upsertCoreSchema``）：evidence / proofCount /
  refined_at / member_schemas / history；
字段名与形态不成体系，也无可校验的写门。

本模块收成一份契约：
- **写面** ``contractObservationMetadata``：evidence 必填且非空（空白过滤后为空 →
  ``ObservationContractError`` 拒写）；``proofCount`` 为非负整数且不小于去重证据数
  （core 证据截断到上限时 proofCount 可大于 evidence 长度，保留既有语义）；
  ``basedOn`` 取直接来源（member_schemas（core 直接输入）> 显式 basedOn > evidence）；
  ``refinedAt`` 归一自 refined_at / induced_at；``contractVersion`` 盖当前版本号。
- **读面** ``observationView``：旧 metadata（无 contractVersion / 旧键名）归一为
  同一视图，旧行 ``contractVersion`` 如实报 0（未盖契约章），不伪装已迁移。
- **版本历史**：``recordConsolidatedObservation`` 校验 + 写 metadata 章 + 调既有
  ``version_control.create_snapshot``（复用 ``memory_versions`` 表，不新建历史表）；
  ``getObservationHistory`` 按作用域读历史。世代/血缘仍走既有 ``lineage``。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 契约版本（写面盖在 metadata.contractVersion；旧行读面如实报 0）
OBSERVATION_CONTRACT_VERSION = 1

#: 观察态实体类型（依赖图上的归纳产物）
OBSERVATION_ENTITY_TYPES = ("schema", "core_schema")


class ObservationContractError(ValueError):
    """观察态 metadata 不满足契约（缺证据/类型非法）——拒写，不静默修补。"""


def _uniqueIds(value: Any, *, field: str, strict: bool) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        if strict:
            raise ObservationContractError(
                f"{field} 必须为字符串列表，实际 {type(value).__name__}"
            )
        return []
    out: List[str] = []
    for item in value:
        if item is None:
            continue
        if not isinstance(item, str):
            if strict:
                raise ObservationContractError(f"{field} 只能包含字符串 id")
            item = str(item)
        sid = item.strip()
        if sid and sid not in out:
            out.append(sid)
    return out


def _scopeOf(metadata: Dict[str, Any], scope: Optional[Iterable[Any]]) -> List[str]:
    raw = list(scope) if scope is not None else metadata.get("scope")
    if not isinstance(raw, (list, tuple)):
        raise ObservationContractError("观察态缺少作用域 scope（须 3 或 4 元非空字符串）")
    cleaned = [str(v).strip() if v is not None else "" for v in raw]
    if len(cleaned) not in (3, 4) or not all(cleaned):
        raise ObservationContractError(f"观察态作用域非法: {raw!r}")
    return cleaned


def _normalizeRefinedAt(metadata: Dict[str, Any]) -> Optional[str]:
    for key in ("refinedAt", "refined_at", "induced_at"):
        value = metadata.get(key)
        if value:
            return str(value)
    return None


def _normalizeProofCount(metadata: Dict[str, Any], evidenceIds: List[str], *, strict: bool) -> int:
    raw = metadata.get("proofCount")
    minimum = len(evidenceIds)
    if raw is None:
        return minimum
    if isinstance(raw, bool) or not isinstance(raw, int):
        if strict:
            raise ObservationContractError(f"proofCount 必须为非负整数，实际 {raw!r}")
        try:
            raw = int(raw)
        except (TypeError, ValueError):
            return minimum
    if raw < 0:
        if strict:
            raise ObservationContractError(f"proofCount 不能为负: {raw}")
        return minimum
    # core 证据有上限截断，proofCount 记录的是去重后总数——可大于 evidence 长度；
    # 但小于 evidence 长度说明计数已失真，按实际数补齐（宁高不低）。
    return max(raw, minimum)


def _normalizeBasedOn(metadata: Dict[str, Any], evidenceIds: List[str]) -> List[str]:
    # core schema 的 member_schemas 是直接输入（最可信）；显式 basedOn 次之，
    # 二者皆无时回落到 evidence（schema 实体的源记忆 id）。
    members = _uniqueIds(metadata.get("member_schemas"), field="member_schemas", strict=False)
    if members:
        return members
    explicit = _uniqueIds(metadata.get("basedOn"), field="basedOn", strict=False)
    if explicit:
        return explicit
    return list(evidenceIds)


def contractObservationMetadata(
    metadata: Optional[Dict[str, Any]],
    *,
    scope: Optional[Iterable[Any]] = None,
) -> Dict[str, Any]:
    """写面契约：校验并归一观察态 metadata（返回新 dict；不通过抛 ObservationContractError）。"""
    if not isinstance(metadata, dict):
        raise ObservationContractError("观察态 metadata 必须为字典")
    out = dict(metadata)
    evidenceIds = _uniqueIds(
        out.get("evidenceIds", out.get("evidence")), field="evidence", strict=True
    )
    if not evidenceIds:
        raise ObservationContractError("观察态必须带非空 evidence（源记忆 id）")
    _scopeOf(out, scope)
    proofCount = _normalizeProofCount(out, evidenceIds, strict=True)
    out["contractVersion"] = OBSERVATION_CONTRACT_VERSION
    out["evidence"] = evidenceIds
    out["proofCount"] = proofCount
    out["basedOn"] = _normalizeBasedOn(out, evidenceIds)
    refinedAt = _normalizeRefinedAt(out)
    if refinedAt:
        out["refinedAt"] = refinedAt
    return out


def validateObservationMetadata(
    metadata: Optional[Dict[str, Any]],
    *,
    scope: Optional[Iterable[Any]] = None,
) -> None:
    """只校验不落盘（缺证据等非法输入抛 ObservationContractError）。"""
    contractObservationMetadata(metadata, scope=scope)


def _field(entity: Any, name: str, default: Any = None) -> Any:
    if isinstance(entity, dict):
        return entity.get(name, default)
    return getattr(entity, name, default)


def observationView(entity: Any) -> Optional[Dict[str, Any]]:
    """读面视图：旧 metadata 归一为契约字段；非观察实体返回 None。"""
    if entity is None:
        return None
    meta = _field(entity, "metadata")
    if not isinstance(meta, dict):
        return None
    entityType = str(_field(entity, "entity_type") or "")
    hasEvidence = bool(meta.get("evidence") or meta.get("evidenceIds"))
    if entityType not in OBSERVATION_ENTITY_TYPES and not (meta.get("contractVersion") or hasEvidence):
        return None
    evidenceIds = _uniqueIds(
        meta.get("evidenceIds", meta.get("evidence")), field="evidence", strict=False
    )
    proofCount = _normalizeProofCount(meta, evidenceIds, strict=False)
    basedOn = _normalizeBasedOn(meta, evidenceIds)
    refinedAt = _normalizeRefinedAt(meta)
    scope = _field(entity, "scope") if not isinstance(entity, dict) else None
    if scope is None:
        raw = meta.get("scope")
        scope = tuple(raw) if isinstance(raw, (list, tuple)) else None
    rawVersion = meta.get("contractVersion")
    try:
        contractVersion = int(rawVersion) if rawVersion is not None else 0
    except (TypeError, ValueError):
        contractVersion = 0
    view = {
        "id": str(_field(entity, "id") or ""),
        "name": str(_field(entity, "name") or meta.get("name") or ""),
        "entityType": entityType,
        "kind": meta.get("kind"),
        "pattern": str(meta.get("pattern") or ""),
        "scope": list(scope) if scope else [],
        "contractVersion": contractVersion,
        "evidenceIds": evidenceIds,
        "proofCount": proofCount,
        "basedOn": basedOn,
        "refinedAt": refinedAt,
        "supersedes": meta.get("supersedes"),
        "mergedFrom": list(meta.get("merged_from") or []),
        "mergedInto": meta.get("mergedInto"),
        "supersededBy": meta.get("supersededBy"),
        "history": list(meta.get("history") or []),
    }
    # HS-07：新鲜度读面（stale/invalid 标记 + 显式提示）；字段单源在 freshness。
    try:
        from neurova.cognitive_layers.memory_layer.freshness import freshnessViewFields

        view.update(freshnessViewFields(meta))
    except Exception:  # noqa: BLE001 - 读面附加失败不阻断契约视图
        pass
    return view


def recordConsolidatedObservation(
    entity: Any,
    *,
    manager: Any = None,
    version_control: Any = None,
    description: str = "",
    author: str = "system",
) -> Dict[str, Any]:
    """写面 helper：契约校验 + metadata 盖章 + 触发既有 version_control 快照。

    快照复用 ``memory_versions``（create_snapshot），不新建历史表；version_control
    解析优先序：显式传入 > 按 manager 解析的版本单例（与 agent_core 装配同口径）>
    无（不落快照）。普通图实体拒绝——不静默当观察态处理。
    """
    if entity is None:
        raise ObservationContractError("观察态实体为空")
    meta = getattr(entity, "metadata", None)
    if not isinstance(meta, dict):
        raise ObservationContractError("观察态实体缺少 metadata 字典")
    entityType = str(getattr(entity, "entity_type", "") or "")
    if entityType not in OBSERVATION_ENTITY_TYPES:
        raise ObservationContractError(f"非观察态实体类型: {entityType or '<empty>'}")
    stamped = contractObservationMetadata(meta, scope=getattr(entity, "scope", None))
    meta.clear()
    meta.update(stamped)

    snapshot: Optional[bool] = None
    if version_control is None and manager is not None:
        from neurova.cognitive_layers.memory_layer.version_control import (
            get_version_control_for_manager,
        )

        version_control = get_version_control_for_manager(
            manager, agent_id=str(getattr(entity, "agent_id", "") or "default")
        )
    if version_control is not None:
        try:
            content = str(meta.get("pattern") or getattr(entity, "name", "") or "")
            snapshotMeta = dict(meta)
            snapshotMeta.update({
                "agent_id": str(getattr(entity, "agent_id", "") or ""),
                "neuser_id": str(getattr(entity, "neuser_id", "") or ""),
                "user_id": str(getattr(entity, "user_id", "") or ""),
                "chat_scope": str(getattr(entity, "chat_scope", "direct") or "direct"),
                "entityType": entityType,
                "name": str(getattr(entity, "name", "") or ""),
            })
            version_control.create_snapshot(
                str(getattr(entity, "id", "")),
                content,
                metadata=snapshotMeta,
                author=author,
                description=description or f"{entityType}:update",
            )
            snapshot = True
        except Exception as e:  # noqa: BLE001 - 版本子系统失败不阻断归纳写（留告警）
            logger.warning("观察态版本快照失败(%s): %s", getattr(entity, "id", ""), e)
            snapshot = False
    view = observationView(entity)
    if view is not None:
        view["snapshotWritten"] = snapshot
    return view


def getObservationHistory(
    version_control: Any,
    observation_id: str,
    scope: Optional[Iterable[Any]] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """按作用域读观察态版本历史（最新在前）；version_control 缺席返回空列表。"""
    if version_control is None:
        return []
    versions = version_control.get_version_history(
        observation_id,
        limit=limit,
        scope=tuple(scope) if scope else None,
    )
    out: List[Dict[str, Any]] = []
    for version in versions:
        raw = version.to_dict() if hasattr(version, "to_dict") else dict(version)
        out.append({
            "version_id": raw.get("version_id"),
            "memory_id": raw.get("memory_id"),
            "version_type": raw.get("version_type"),
            "timestamp": raw.get("timestamp"),
            "content": raw.get("content"),
            "description": raw.get("description"),
            "author": raw.get("author"),
            "parent_version_id": raw.get("parent_version_id"),
        })
    return out


def getObservation(
    graph: Any,
    observation_id: str,
    *,
    scope: Optional[Iterable[Any]] = None,
) -> Optional[Dict[str, Any]]:
    """从依赖图按作用域取观察态视图；不存在/跨作用域/非观察实体返回 None。"""
    if graph is None:
        return None
    entity = graph.get_entity(observation_id, scope=tuple(scope) if scope else None)
    return observationView(entity)
