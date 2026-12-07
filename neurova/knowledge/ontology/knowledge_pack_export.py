# -*- coding: utf-8 -*-
"""AH-9 P2：知识包导出快照（只读、租户取登录态、格式层复用）。"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.core.tenant_scope import requireTenant
from neurova.core.time_utils import nowIso

from .knowledge_pack import (
    MAX_PACK_BYTES,
    PackTooLarge,
    PackValidationError,
    sealPack,
    validatePack,
)

logger = get_logger(__name__)

_TERM_FIELDS = (
    ("term_id", "termId"), ("kind", "kind"), ("label", "label"),
    ("parent_term_id", "parentTermId"), ("domain_terms", "domain"),
    ("range_terms", "rangeTerms"), ("range_kinds", "rangeKinds"),
    ("cardinality", "cardinality"), ("disjoint_with", "disjointWith"),
    ("required_props", "requiredProps"), ("inverse_of", "inverseOf"),
    ("symmetric", "symmetric"), ("transitive", "transitive"),
    ("aliases", "aliases"), ("external_iris", "externalIris"),
    ("definition", "definition"), ("datatype", "datatype"),
    ("namespace", "namespace"), ("deprecated", "deprecated"),
    ("replaced_by", "replacedBy"), ("identity_keys", "identityKeys"),
    ("labels", "labels"), ("alt_labels", "altLabels"), ("module", "module"),
    ("qualifier_schema", "qualifierSchema"), ("conflict_policy", "conflictPolicy"),
    ("version", "version"),
)


def _termProjection(term: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for source, target in _TERM_FIELDS:
        value = term.get(source)
        if value in (None, "", [], {}):
            continue
        out[target] = value
    return out


def _spanOf(store: Any, factId: str) -> Optional[Dict[str, Any]]:
    try:
        for assertion in store.assertions(factId):
            if assertion.get("source_span"):
                return assertion["source_span"]
    except Exception as exc:  # noqa: BLE001 - 断言缺失不阻断导出（span 可选）
        logger.debug("断言 span 读取失败，按缺失处理: %s", exc)
        return None
    return None


def buildKnowledgePack(
    store: Any,
    registry: Any,
    *,
    tenantId: str,
    agentId: str,
    packId: str,
    packVersion: str,
    formatVersion: int = 1,
    schemaVersion: Optional[int] = None,
    license: str = "",
    upstream: str = "",
    createdAt: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """构建知识包并自校验；返回 (pack, 排除计数)。"""
    tenant = requireTenant(tenantId)
    agent = str(agentId or "").strip()
    if not agent:
        raise PackValidationError("agent_required")
    if formatVersion not in (1, 2):
        raise PackValidationError("formatVersionUnsupported")
    schema = 61 if schemaVersion is None else int(schemaVersion)
    if formatVersion == 2 and schema < 61:
        raise PackValidationError("external_keys_unsupported")

    stats = {"derivedSkipped": 0, "sharedSkipped": 0,
             "eventsSkipped": 0, "narrativeSkipped": 0,
             "hasStateSkipped": 0}

    terms = [_termProjection(t) for t in registry.terms(tenantId=tenant)]

    subjects = store.listSubjects(agent, tenantId=tenant, includeEvents=False)
    allSubjects = store.listSubjects(agent, tenantId=tenant, includeEvents=True)
    stats["eventsSkipped"] += max(0, len(allSubjects) - len(subjects))
    subjectOut = []
    for subject in subjects:
        row = {"label": subject["canonical_label"],
               "aliases": list(subject.get("aliases") or [])}
        if formatVersion == 2:
            if subject.get("external_key"):
                row["externalKey"] = str(subject["external_key"])
            if subject.get("type_term_id"):
                row["type"] = str(subject["type_term_id"])
        subjectOut.append(row)

    normalFacts = store.searchableFacts(agentId=agent, tenantId=tenant)
    allFacts = store.searchableFacts(agentId=agent, tenantId=tenant,
                                     includeEvents=True)
    stats["eventsSkipped"] += max(0, len(allFacts) - len(normalFacts))
    withNarratives = store.searchableFacts(agentId=agent, tenantId=tenant,
                                           includeNarratives=True)
    stats["narrativeSkipped"] += max(0, len(withNarratives) - len(normalFacts))

    facts = []
    for fact in normalFacts:
        qualifier = dict(fact.get("qualifier") or {})
        if str(qualifier.get("derived_by") or ""):
            stats["derivedSkipped"] += 1
            continue
        if str(qualifier.get("shared_from") or ""):
            stats["sharedSkipped"] += 1
            continue
        if str(fact.get("predicate_term_id") or "") == "has_state":
            # AH-13：状态机当前值不随包迁移（importer 显式拒收 has_state）。
            stats["hasStateSkipped"] += 1
            continue
        row = {
            "subjectLabel": str(fact.get("canonical_label") or ""),
            "predicate": str(fact.get("predicate_term_id") or ""),
            "object": str(fact.get("object_term") or ""),
            "content": str(fact.get("content") or ""),
            "qualifier": qualifier,
            "validFrom": fact.get("valid_from"),
            "validUntil": fact.get("valid_until"),
            "category": str(fact.get("category") or ""),
            "relationKind": str(fact.get("relation_kind") or "literal"),
            "recordKind": "triple",
            "sourceCreatedAt": fact.get("source_created_at"),
            "sourceModifiedAt": fact.get("source_modified_at"),
        }
        span = _spanOf(store, fact["fact_id"])
        if span:
            row["sourceSpan"] = span
        facts.append(row)
    facts = [f for f in facts if f["subjectLabel"]]

    pack = {
        "format": "neurova-knowledge-pack",
        "formatVersion": int(formatVersion),
        "packId": str(packId or "").strip(),
        "packVersion": str(packVersion or "").strip(),
        "license": str(license or ""),
        "upstream": str(upstream or ""),
        "createdAt": createdAt or nowIso(),
        "inventory": {
            "tenantId": tenant,
            "agentId": agent,
            "sections": {},
            "digest": "",
            "vectorManifest": {"engine": "", "note": "只作诊断，不校验"},
        },
        "terms": terms,
        "subjects": subjectOut,
        "facts": facts,
    }
    sealPack(pack)
    validatePack(pack, requireSchemaVersion=schema)
    raw = __import__("json").dumps(pack, ensure_ascii=False).encode("utf-8")
    if len(raw) > MAX_PACK_BYTES:
        raise PackTooLarge("pack_too_large")
    return pack, stats
