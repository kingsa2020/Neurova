# -*- coding: utf-8 -*-
"""知识抽取响应契约（AH-2）：封闭字段 + 引用范围 + 限额 + 数字接地判据。

只做**校验与整形**，不做落库、不调模型、不读环境变量（模式由调用方传入）。
单一事实源：本模块是抽取响应结构的唯一判据；`graph_bridge` 只消费结果。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Collection, Dict, List, Optional, Tuple

EXTRACTION_CONTRACT_VERSION = "v2"

_ENTITY_KEYS = frozenset({"label", "type", "description", "references", "role"})
_RELATION_KEYS = frozenset({"source", "target", "type", "qualifier", "references"})


@dataclass(frozen=True)
class ExtractionLimits:
    maxEntities: int = 12
    maxRelations: int = 20
    maxDescription: int = 500
    maxQualifierKeys: int = 12


@dataclass(frozen=True)
class ExtractionIssue:
    code: str
    path: str
    message: str


@dataclass
class ContractResult:
    data: Dict[str, Any]
    issues: List[ExtractionIssue] = field(default_factory=list)

    def issueCounts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for issue in self.issues:
            counts[issue.code] = counts.get(issue.code, 0) + 1
        return counts


def _issue(result: ContractResult, code: str, path: str, message: str) -> None:
    result.issues.append(ExtractionIssue(code=code, path=path, message=message))


def _text(value: Any) -> str:
    return str(value or "").strip()


def _refs(value: Any, *, path: str, itemCount: int,
          result: ContractResult) -> List[int]:
    if value is None:
        _issue(result, "ref_missing", path, "缺少 references（1-based 片段 id 列表）")
        return []
    if not isinstance(value, (list, tuple)):
        _issue(result, "schema_type", path, "references 必须是数组")
        return []
    refs: List[int] = []
    for index, raw in enumerate(value):
        if isinstance(raw, bool) or not isinstance(raw, int):
            _issue(result, "schema_type", "%s[%d]" % (path, index), "references 必须是整数")
            continue
        if itemCount and not (1 <= raw <= itemCount):
            _issue(result, "ref_out_of_range", "%s[%d]" % (path, index),
                   "引用越界：%r（合法 1..%d）" % (raw, itemCount))
            continue
        if raw not in refs:
            refs.append(raw)
    return refs


def _qualifier(value: Any, *, path: str, limits: ExtractionLimits,
               result: ContractResult) -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        _issue(result, "schema_type", path, "qualifier 必须是对象")
        return {}
    if len(value) > limits.maxQualifierKeys:
        _issue(result, "limit_exceeded", path,
               "qualifier 键数 %d 超过上限 %d" % (len(value), limits.maxQualifierKeys))
        value = dict(list(value.items())[: limits.maxQualifierKeys])
    return dict(value)


def _roleOf(item: Dict[str, Any]) -> str:
    """实体角色归一：actor|location|other；缺失/非法归 other（不臆测）。"""
    role = str(item.get("role") or "").strip().lower()
    return role if role in ("actor", "location", "other") else "other"


def validateExtractionPayload(
    raw: Any,
    *,
    allowedEntityTypes: Optional[Collection[str]] = None,
    allowedRelationTypes: Optional[Collection[str]] = None,
    contentItemCount: int = 0,
    limits: Optional[ExtractionLimits] = None,
) -> ContractResult:
    """校验抽取响应并返回可落库子集。

    结构性坏项（无 label / 无端点 / 类型不对）丢弃；未知类型、缺 description、
    缺 references 只记 issue 不丢——类型越界仍由 graph_bridge 落 custom 或候选审批，
    这里不替治理做决定。未知顶层/未知条目字段记 issue 后忽略。
    """
    limits = limits or ExtractionLimits()
    result = ContractResult(data={"entities": [], "relations": []})
    if not isinstance(raw, dict):
        _issue(result, "schema_type", "$", "响应必须是 JSON 对象")
        return result
    for key in raw.keys():
        if key not in ("entities", "relations"):
            _issue(result, "schema_extra", "$.%s" % key, "契约外顶层字段，已忽略")

    entityTypes = set(allowedEntityTypes or [])
    relationTypes = set(allowedRelationTypes or [])

    entities: List[Dict[str, Any]] = []
    rawEntities = raw.get("entities")
    if rawEntities is None:
        _issue(result, "schema_missing", "$.entities", "缺少 entities 数组")
        rawEntities = []
    if not isinstance(rawEntities, (list, tuple)):
        _issue(result, "schema_type", "$.entities", "entities 必须是数组")
        rawEntities = []
    if len(rawEntities) > limits.maxEntities:
        _issue(result, "limit_exceeded", "$.entities",
               "实体数 %d 超过上限 %d" % (len(rawEntities), limits.maxEntities))
    for index, item in enumerate(list(rawEntities)[: limits.maxEntities]):
        path = "$.entities[%d]" % index
        if not isinstance(item, dict):
            _issue(result, "schema_type", path, "实体必须是对象")
            continue
        for key in item.keys():
            if key not in _ENTITY_KEYS:
                _issue(result, "schema_extra", path + "." + str(key), "契约外字段，已忽略")
        label = _text(item.get("label"))
        kind = _text(item.get("type"))
        if not label:
            _issue(result, "schema_missing", path + ".label", "label 不能为空")
            continue
        if not kind:
            _issue(result, "schema_missing", path + ".type", "type 不能为空")
            continue
        if entityTypes and kind not in entityTypes:
            _issue(result, "unknown_entity_type", path + ".type", "未登记实体类型: %s" % kind)
        description = _text(item.get("description"))
        if not description:
            _issue(result, "description_missing", path + ".description",
                   "缺少角色描述（V2 契约要求描述该实体在片段中的角色）")
        elif len(description) > limits.maxDescription:
            _issue(result, "limit_exceeded", path + ".description", "描述超长，已截断")
            description = description[: limits.maxDescription]
        entities.append({
            "label": label,
            "type": kind,
            "role": _roleOf(item),
            "description": description,
            "references": _refs(item.get("references"), path=path + ".references",
                                itemCount=contentItemCount, result=result),
        })
    result.data["entities"] = entities

    knownLabels = {entity["label"] for entity in entities}
    relations: List[Dict[str, Any]] = []
    rawRelations = raw.get("relations")
    if rawRelations is None:
        _issue(result, "schema_missing", "$.relations", "缺少 relations 数组")
        rawRelations = []
    if not isinstance(rawRelations, (list, tuple)):
        _issue(result, "schema_type", "$.relations", "relations 必须是数组")
        rawRelations = []
    if len(rawRelations) > limits.maxRelations:
        _issue(result, "limit_exceeded", "$.relations",
               "关系数 %d 超过上限 %d" % (len(rawRelations), limits.maxRelations))
    for index, item in enumerate(list(rawRelations)[: limits.maxRelations]):
        path = "$.relations[%d]" % index
        if not isinstance(item, dict):
            _issue(result, "schema_type", path, "关系必须是对象")
            continue
        for key in item.keys():
            if key not in _RELATION_KEYS:
                _issue(result, "schema_extra", path + "." + str(key), "契约外字段，已忽略")
        source = _text(item.get("source"))
        target = _text(item.get("target"))
        kind = _text(item.get("type"))
        if not source or not target:
            _issue(result, "schema_missing", path, "source/target 不能为空")
            continue
        if source not in knownLabels or target not in knownLabels:
            _issue(result, "unknown_endpoint", path,
                   "关系端点不在 entities 中：%s -> %s" % (source, target))
            continue
        if not kind:
            _issue(result, "schema_missing", path + ".type", "type 不能为空")
            continue
        if relationTypes and kind not in relationTypes:
            _issue(result, "unknown_relation_type", path + ".type", "未登记关系类型: %s" % kind)
        relations.append({
            "source": source,
            "target": target,
            "type": kind,
            "qualifier": _qualifier(item.get("qualifier"), path=path + ".qualifier",
                                    limits=limits, result=result),
            "references": _refs(item.get("references"), path=path + ".references",
                                itemCount=contentItemCount, result=result),
        })
    result.data["relations"] = relations
    return result


__all__ = [
    "EXTRACTION_CONTRACT_VERSION",
    "ContractResult",
    "ExtractionIssue",
    "ExtractionLimits",
    "validateExtractionPayload",
]
