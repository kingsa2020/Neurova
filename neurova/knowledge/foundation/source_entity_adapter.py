# -*- coding: utf-8 -*-
"""O2：源实体坐标适配器（源 ID/标签 → 唯一 `subject_key`）。

坐标统一、词表分开：源侧 ID 拼成 `sourceType:sourceId` 作为显式身份键；
同键不同标签（源系统改名）沿用原主体，不新建第二行；不同源同名标签共享
既有主体，不因来源不同各建一套。冲突裁决仍按 `subject_key + 时间窗`，
不在这里判值。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional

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
        try:
            return self.store.upsertSubject(
                self.agentId,
                label,
                aliases=aliases,
                typeTermId=typeTermId,
                tenantId=self.tenantId,
                externalKey=externalKey,
            )
        except ValueError as exc:
            message = str(exc)
            existing = self.store.subjectKeyByExternalKey(
                self.agentId, externalKey, self.tenantId
            )
            if existing:
                return existing
            if _EXTERNAL_KEY_TAKEN_MARK in message:
                byLabel = self.store.resolveSubjectKey(
                    self.agentId, label, self.tenantId
                )
                if byLabel:
                    return byLabel
            raise
