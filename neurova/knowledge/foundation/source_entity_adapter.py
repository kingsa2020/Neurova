# -*- coding: utf-8 -*-
"""O2：源实体坐标适配器（源 ID/标签 → 唯一 `subject_key`）。

坐标统一、词表分开：源侧 ID 拼成 `sourceType:sourceId` 作为显式身份键；
同键不同标签（源系统改名）沿用原主体，不新建第二行；不同源同名标签共享
既有主体，不因来源不同各建一套。冲突裁决仍按 `subject_key + 时间窗`，
不在这里判值。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

#: `upsertSubject` 的显式身份冲突文案；命中时按“同一实体”回退读既有坐标。
_EXTERNAL_KEY_TAKEN_MARK = "已持有不同 external_key"


def sourceEntityKey(sourceScope: str, entityId: str) -> str:
    """外部身份键的唯一构造点：`scope:entity`；空段显式拒绝。"""
    scope = str(sourceScope or "").strip()
    entity = str(entityId or "").strip()
    if not scope or not entity:
        raise ValueError("sourceScope/entityId 不能为空")
    return f"{scope}:{entity}"


@dataclass(frozen=True)
class SourceEntityAdapter:
    """把一个外部源的实体标识映射到本体的唯一主体坐标。"""

    store: Any
    sourceType: str
    tenantId: str = "default"
    agentId: str = "default"

    def sourceKey(self, sourceId: str) -> str:
        return sourceEntityKey(self.sourceType, sourceId)

    def resolve(
        self,
        sourceId: str,
        label: str,
        aliases: Optional[List[str]] = None,
        typeTermId: Optional[str] = None,
    ) -> str:
        """源实体 → `subject_key`。

        同源同 ID：命中既有坐标；标签漂移沿用原坐标（不新建主体）。
        跨源同名：共享既有坐标；显式键冲突时回退到标签坐标。
        其它类型/身份冲突如实上抛，不静默吞。
        """
        externalKey = self.sourceKey(sourceId)
        sourceRefs = [{"sourceScope": self.sourceType, "sourceId": str(sourceId)}]
        try:
            return self.store.upsertSubject(
                self.agentId,
                label,
                aliases=aliases,
                typeTermId=typeTermId,
                tenantId=self.tenantId,
                externalKey=externalKey,
                sourceRefs=sourceRefs,
            )
        except ValueError as exc:
            message = str(exc)
            existing = self.store.subjectKeyByExternalKey(
                self.agentId, externalKey, self.tenantId
            )
            if existing:
                self.store.linkSubjectSourceIds(
                    self.agentId, existing, sourceRefs, tenantId=self.tenantId)
                return existing
            if _EXTERNAL_KEY_TAKEN_MARK in message:
                byLabel = self.store.resolveSubjectKey(
                    self.agentId, label, self.tenantId
                )
                if byLabel:
                    self.store.linkSubjectSourceIds(
                        self.agentId, byLabel, sourceRefs, tenantId=self.tenantId)
                    return byLabel
            raise


def backfillGraphSubjectKeys(
    graph: Any,
    store: Any,
    *,
    agentId: str = "default",
    tenantId: str = "default",
    dryRun: bool = False,
) -> Dict[str, Any]:
    """把已有 dependency_graph 历史实体按唯一名称/别名回填到既有 subject_key。

    只做确定性唯一匹配：同名/别名在同 agent+tenant 下命中恰好一个知识主体才
    绑定；多个命中记 ambiguous 跳过；不新建主体、不改已有非空映射。
    """
    from neurova.cognitive_layers.memory_layer.dependency_graph import _entityNames
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeName

    subjects = store.listSubjects(str(agentId), tenantId=str(tenantId))
    labelIndex: Dict[str, set] = {}
    for row in subjects:
        key = str(row.get("subject_key") or "").strip()
        if not key:
            continue
        labels = [row.get("canonical_label")]
        labels.extend(list(row.get("aliases") or []))
        for label in labels:
            normalized = normalizeName(str(label or ""))
            if normalized:
                labelIndex.setdefault(normalized, set()).add(key)

    stats = {
        "agentId": str(agentId),
        "tenantId": str(tenantId),
        "dryRun": bool(dryRun),
        "scanned": 0,
        "matched": 0,
        "bound": 0,
        "wouldBind": 0,
        "alreadyBound": 0,
        "ambiguous": 0,
        "noMatch": 0,
        "conflicts": 0,
    }
    for entity in list(graph.entities.values()):
        if str(getattr(entity, "agent_id", "") or "") != str(agentId):
            continue
        stats["scanned"] += 1
        if str(getattr(entity, "subject_key", "") or "").strip():
            stats["alreadyBound"] += 1
            continue
        candidates = set()
        for name in _entityNames(entity):
            candidates.update(labelIndex.get(name, set()))
        if not candidates:
            stats["noMatch"] += 1
            continue
        if len(candidates) > 1:
            stats["ambiguous"] += 1
            continue
        stats["matched"] += 1
        if dryRun:
            stats["wouldBind"] += 1
            continue
        if graph.bindSubjectKey(entity.id, next(iter(candidates))):
            stats["bound"] += 1
        else:
            stats["conflicts"] += 1
    return stats
