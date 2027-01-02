# -*- coding: utf-8 -*-
"""AH-9 P3：知识包导入（预检/租户映射/咽喉批量写/登记）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

from .knowledge_pack import (
    PackValidationError,
    contentDigest,
    validatePack,
)

logger = get_logger(__name__)
_RESERVED_QUALIFIER_KEYS = {"derived_by", "shared_from"}


def _termsConflicts(registry: Any, pack: Dict[str, Any], tenant: str) -> List[str]:
    out = []
    for term in pack.get("terms") or []:
        termId = str(term.get("termId") or "")
        current = registry.term(termId, tenantId=tenant) if termId else None
        if current is None:
            continue
        if str(current.get("kind") or "") != str(term.get("kind") or "") or \
                str(current.get("label") or "") != str(term.get("label") or ""):
            out.append(termId)
    return out


def _baseline(store: Any, agentId: str, tenantId: str):
    from neurova.core.tenant_db import TenantConnection
    from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

    scope = TenantScope(str(tenantId or "default").strip() or "default")
    connection = TenantConnection(store.connection, scope=scope)
    sql = (
        "SELECT subject_key, predicate_term_id, object_term, qualifier_hash,"
        " content_key, content FROM knowledge_facts WHERE " + tenantSqlPredicate()
        + " AND agent_id = :agentId"
    )
    with store._lock:
        try:
            rows = connection.fetchAll(sql, {"agentId": agentId})
        finally:
            connection.close()
    triples = {}
    contents = {}
    for row in rows:
        d = dict(row)
        triple = (str(d.get("subject_key") or ""), str(d.get("predicate_term_id") or ""),
                  str(d.get("object_term") or ""), str(d.get("qualifier_hash") or ""))
        triples[triple] = d
        from neurova.core.content_identity import normalized_key as _nk

        key = _nk(str(d.get("content_key") or d.get("content") or "")) or ""
        if key:
            contents.setdefault(str(key), []).append(d)
    return triples, contents


def precheckPack(store: Any, pack: Dict[str, Any], *, targetTenantId: str,
                 targetAgentId: str, registry: Any = None,
                 requireSchemaVersion: Optional[int] = None,
                 tenantMapping: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """只读预检：不写库。返回可直接驱动导入的计数与待写行。"""
    from neurova.core.content_identity import normalized_key

    report = validatePack(pack, requireSchemaVersion=requireSchemaVersion)
    tenant = str(targetTenantId or "").strip()
    agent = str(targetAgentId or "").strip()
    if not tenant or not agent:
        raise PackValidationError("tenant_agent_required")
    inventory = pack.get("inventory") or {}
    srcTenant = str(inventory.get("tenantId") or "")
    if srcTenant != tenant:
        mapping = tenantMapping or {}
        if str(mapping.get("from") or "") != srcTenant or                 str(mapping.get("to") or "") != tenant:
            raise PackValidationError("tenant_mismatch")

    if registry is None:
        from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

        registry = OntologyTermRegistry(store)
    termsConflicts = _termsConflicts(registry, pack, tenant)

    triples, contentsByKey = _baseline(store, agent, tenant)
    subjectsByLabel = {}
    from neurova.core.tenant_db import TenantConnection
    from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

    scope = TenantScope(tenant)
    connection = TenantConnection(store.connection, scope=scope)
    subjectsSql = (
        "SELECT subject_key, canonical_label FROM knowledge_subjects WHERE "
        + tenantSqlPredicate() + " AND agent_id = :agentId"
    )
    with store._lock:
        try:
            rows = connection.fetchAll(subjectsSql, {"agentId": agent})
        finally:
            connection.close()
    for row in rows:
        subjectsByLabel.setdefault(str(row["canonical_label"] or ""), []).append(row["subject_key"])

    deduped = contentConflicts = 0
    pending: List[Dict[str, Any]] = []
    pendingTriples = set()
    pendingContents = set()
    for fact in pack.get("facts") or []:
        if str(fact.get("predicate") or "") == "has_state":
            # pack_import 无状态机校验/supersede；任何 has_state 都不得静默落 active。
            raise PackValidationError("state_plan_import_unsupported")
        subjectLabel = str(fact.get("subjectLabel") or "")
        subjectKeys = subjectsByLabel.get(subjectLabel) or []
        from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

        qhash = KnowledgeFactStore.qualifierHashOf(fact.get("qualifier") or {})
        triple = (subjectLabel, str(fact.get("predicate")), str(fact.get("object")), qhash)
        tripleHit = None
        for sk in subjectKeys:
            hit = triples.get((sk, triple[1], triple[2], qhash))
            if hit is not None:
                tripleHit = hit
                break
        ckey = normalized_key(str(fact.get("content") or "")) or None
        if tripleHit is not None or triple in pendingTriples:
            deduped += 1
            continue
        if ckey and (contentsByKey.get(ckey) or ckey in pendingContents):
            contentConflicts += 1
            continue
        pending.append(fact)
        pendingTriples.add(triple)
        if ckey:
            pendingContents.add(ckey)
    return {
        **report,
        "factsDeduped": deduped,
        "contentConflicts": contentConflicts,
        "tripleConflicts": 0,
        "termsConflicts": termsConflicts,
        "pendingFacts": pending,
    }


def _qualifierOk(registry: Any, tenantId: str, item: Dict[str, Any]) -> bool:
    qualifier = dict(item.get("qualifier") or {})
    if _RESERVED_QUALIFIER_KEYS & set(qualifier):
        return False
    predicate = str(item.get("predicate") or "")
    current = registry.term(predicate, tenantId=tenantId) if predicate else None
    schema = dict((current or {}).get("qualifier_schema") or {})
    return not schema or set(qualifier) <= set(schema)


def importKnowledgePack(
    store: Any,
    pack: Dict[str, Any],
    *,
    targetTenantId: str,
    targetAgentId: str,
    tenantMapping: Optional[Dict[str, str]] = None,
    registry: Any = None,
    dropScopeFn: Any = None,
    actorId: str = "",
    reason: str = "",
) -> Dict[str, Any]:
    """导入：预检→术语补齐→主体→事实（pack_import profile）→登记。

    任一预检失败整包抛出（不写）；写入期单条失败计 findings，登记只在成功提交。
    """
    from neurova.knowledge.foundation.admission import AdmissionRequest, productionAdmissionGate
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    inventory = pack.get("inventory") or {}
    srcTenant = str(inventory.get("tenantId") or "")
    targetTenant = str(targetTenantId or "").strip()
    agent = str(targetAgentId or "").strip()
    if not targetTenant or not agent:
        raise PackValidationError("tenant_agent_required")
    remapped = False
    if srcTenant != targetTenant:
        mapping = tenantMapping or {}
        if str(mapping.get("from") or "") != srcTenant or \
                str(mapping.get("to") or "") != targetTenant:
            raise PackValidationError("tenant_mismatch")
        remapped = True

    # 1) 预检（目标租户口径；registry 漂移在登记步同事务判）
    pre = precheckPack(store, pack, targetTenantId=targetTenant,
                       targetAgentId=agent, registry=registry,
                       tenantMapping=tenantMapping)
    digest = pre["contentDigest"]
    terms_conflicts = pre["termsConflicts"]
    termsJson = json.dumps([dict(t) for t in (pack.get("terms") or [])],
                         ensure_ascii=False, sort_keys=True)

    # 2) 术语补缺（seedMissing 只补缺；冲突已由预检产出）
    terms = [dict(t) for t in (pack.get("terms") or [])]
    registry2 = registry or OntologyTermRegistry(store)
    termsAdded = registry2.seedMissing(
        terms, tenantId=targetTenant, actorId=actorId,
        reason=str(reason or ("知识包导入：%s" % (pack.get("packId") or ""))))

    # 3) 主体先行（v2 externalKey/type；v1 只有 label/aliases）
    from neurova.knowledge.foundation.knowledge_facts import normalizeLabel
    from neurova.core.tenant_db import TenantConnection
    from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

    existingLabels = set()
    scope = TenantScope(targetTenant)
    connection = TenantConnection(store.connection, scope=scope)
    labelsSql = (
        "SELECT canonical_label FROM knowledge_subjects WHERE " + tenantSqlPredicate()
        + " AND agent_id = :agentId"
    )
    with store._lock:
        try:
            rows = connection.fetchAll(labelsSql, {"agentId": agent})
        finally:
            connection.close()
    for row in rows:
        existingLabels.add(normalizeLabel(row["canonical_label"] or ""))
    subjectsAdded = 0
    for subject in pack.get("subjects") or []:
        label = str(subject.get("label") or "")
        labelKey = normalizeLabel(label)
        store.upsertSubject(agent, label,
                            aliases=list(subject.get("aliases") or []),
                            typeTermId=str(subject.get("type") or "") or None,
                            tenantId=targetTenant,
                            externalKey=str(subject.get("externalKey") or "") or None)
        if labelKey not in existingLabels:
            subjectsAdded += 1
            existingLabels.add(labelKey)

    # 4) 事实：统一经咽喉；同内容异三元组在预检已剔除，这里只批量写 pending
    gate = productionAdmissionGate(store, toolVersion="knowledge-pack",
                                   profile="pack_import")
    requests = []
    reservedSkipped = 0
    medium = "pack:%s@%s" % (pack.get("packId"), pack.get("packVersion"))
    for fact in pre["pendingFacts"]:
        if not _qualifierOk(registry2, targetTenant, fact):
            reservedSkipped += 1
            continue
        statement = "%s %s %s" % (fact.get("subjectLabel"), fact.get("predicate"),
                                  fact.get("object"))
        requests.append(AdmissionRequest(
            agentId=agent, tenantId=targetTenant,
            subjectLabel=str(fact.get("subjectLabel") or ""),
            predicateTermId=str(fact.get("predicate") or ""),
            objectTerm=str(fact.get("object") or ""),
            content=str(fact.get("content") or statement),
            relationKind=str(fact.get("relationKind") or "literal"),
            recordKind=str(fact.get("recordKind") or "triple"),
            qualifier=dict(fact.get("qualifier") or {}),
            validFrom=fact.get("validFrom"), validUntil=fact.get("validUntil"),
            category=str(fact.get("category") or ""),
            sourceCreatedAt=fact.get("sourceCreatedAt"),
            sourceModifiedAt=fact.get("sourceModifiedAt"),
            strictTenant=True,
            rejectOnTripleConflict=True,
            assertions=[{"actorType": "importer", "actorId": medium,
                         "mediumRef": medium, "statementText": statement,
                         **({"sourceSpan": fact["sourceSpan"]}
                            if fact.get("sourceSpan") else {})}],
            evidenceText=statement,
            activityKind="import", activityBasis=medium,
        ))
    factsAdded = 0
    with store.batchScope():
        findings = gate.admitBatch(requests) if requests else []
        factsAdded = sum(1 for f in findings if f.get("ok"))
        # 5) 登记（同事务；漂移整包回滚）
        registryConnection = TenantConnection(store.connection, scope=scope)
        try:
            with store._lock:
                existing = registryConnection.fetchOne(
                    "SELECT content_digest FROM knowledge_pack_registry WHERE "
                    + tenantSqlPredicate()
                    + " AND pack_id = :packId AND pack_version = :packVersion",
                    {"packId": str(pack.get("packId")),
                     "packVersion": str(pack.get("packVersion"))})
            if existing is not None and str(existing[0] or "") != digest:
                raise PackValidationError("pack_registry_drift")
            with store._lock, store._conn:
                registryConnection.execute(
                    "INSERT OR IGNORE INTO knowledge_pack_registry"
                    " (tenant_id, pack_id, pack_version, content_digest,"
                    " source_tenant_id, source_agent_id, agent_id,"
                    " terms_json, created_at)"
                    " VALUES (:__tenantScope, :packId, :packVersion, :digest,"
                    " :sourceTenantId, :sourceAgentId, :agentId, :termsJson,"
                    " :createdAt)",
                    {"packId": str(pack.get("packId")),
                     "packVersion": str(pack.get("packVersion")), "digest": digest,
                     "sourceTenantId": srcTenant,
                     "sourceAgentId": str(inventory.get("agentId") or ""),
                     "agentId": agent, "termsJson": termsJson,
                     "createdAt": datetime.now(timezone.utc).isoformat()})
        finally:
            registryConnection.close()
    indexDrop = {"files": 0}
    if dropScopeFn is not None:
        try:
            indexDrop = dropScopeFn(targetTenant, agent) or {"files": 0}
        except Exception as exc:  # noqa: BLE001
            # 对外只给稳定错误码；异常原文进日志（CodeQL py/stack-trace-exposure）。
            indexDrop = {"files": 0, "error": "index_drop_failed"}
            logger.warning("knowledge_pack dropScope 失败（索引可重建）: %s", exc)
    return {
        "termsAdded": termsAdded,
        "termsConflicts": terms_conflicts,
        "subjectsAdded": subjectsAdded,
        "factsAdded": factsAdded,
        "factsDeduped": pre["factsDeduped"],
        "tripleConflicts": pre["tripleConflicts"],
        "contentConflicts": pre["contentConflicts"],
        "factsSkippedReserved": reservedSkipped,
        "remapped": remapped,
        "typesSkipped": 0,
        "externalKeysSkipped": 0,
        "checksumOk": True,
        "contentDigest": digest,
        "conflictJudgement": "skipped",
        "indexDrop": indexDrop,
    }


def verifyKnowledgePack(store: Any, *, tenantId: str, packId: str,
                        packVersion: str, pack: Dict[str, Any]) -> Dict[str, Any]:
    from neurova.core.tenant_db import TenantConnection
    from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

    tenant = str(tenantId or "").strip()
    scope = TenantScope(tenant or "default")
    connection = TenantConnection(store.connection, scope=scope)
    sql = (
        "SELECT content_digest, source_tenant_id, source_agent_id, terms_json"
        " FROM knowledge_pack_registry WHERE " + tenantSqlPredicate()
        + " AND pack_id = :packId AND pack_version = :packVersion"
    )
    with store._lock:
        try:
            row = connection.fetchOne(
                sql, {"packId": str(packId), "packVersion": str(packVersion)})
        finally:
            connection.close()
    if row is None:
        return {"integrity": "missing", "registered_digest": "",
                "computed_digest": contentDigest(pack)}
    registered = str(row[0] or "")
    # 重建包来自目标库：身份栏是导入目标，术语栏含目标库内置/既有术语；
    # 登记摘要按来源包算，比较前把这两栏归一回来源范围。
    sourcePack = dict(pack)
    inventory = dict(sourcePack.get("inventory") or {})
    if str(row[1] or ""):
        inventory["tenantId"] = str(row[1])
    if str(row[2] or ""):
        inventory["agentId"] = str(row[2])
    sourcePack["inventory"] = inventory
    sourceTerms = [dict(term) for term in json.loads(row[3] or "[]")]
    sourcePack["terms"] = sourceTerms
    computed = contentDigest(sourcePack)
    currentById = {str(term.get("termId") or ""): term
                   for term in (pack.get("terms") or [])}
    termsDrift = []
    for sourceTerm in sourceTerms:
        termId = str(sourceTerm.get("termId") or "")
        current = currentById.get(termId)
        if current is None or any(current.get(field) != value
                                  for field, value in sourceTerm.items()):
            termsDrift.append(termId)
    return {"integrity": "ok" if registered == computed and not termsDrift else "drift",
            "registered_digest": registered, "computed_digest": computed,
            "termsDrift": termsDrift}
