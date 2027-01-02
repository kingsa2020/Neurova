# -*- coding: utf-8 -*-
"""AJ-5 规则外推缺口挖掘（只读报告；主文档 §5.5 选项 A）。

对声明的关系公理（transitive / inverse / symmetric；另识别 ontology_rules
里同谓词传递规则）做**独立读侧外推**，与当前 active 事实核对，挖出
「应可推导但缺事实」的缺口：

- `transitive_missing`：传递闭包存在而直接事实缺失（evidence 带路径与源 fact id）；
- `inverse_missing`：逆关系声明下反向事实缺失；
- `symmetric_missing`：对称关系声明下反向事实缺失。

严格只读：全部经 `store.queryReadOnly`，不写事实/本体/候选队列/台账。
本模块只出报告，不自动写入（选项 A）；若后续拍板选项 B 才接候选队列。
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from typing import Any, Dict, List, Optional, Set, Tuple

from neurova.core.tenant_db import TenantConnection
from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate
from ..foundation.knowledge_facts import KnowledgeFactStore, normalizeLabel


def _relationTerms(store: Any, tenant: str) -> List[Dict[str, Any]]:
    scope = TenantScope(str(tenant or "default").strip() or "default")
    connection = TenantConnection(store.connection, scope=scope)
    sql = (
        "SELECT term_id, label, transitive, inverse_of, symmetric"
        " FROM ontology_terms WHERE " + tenantSqlPredicate()
        + " AND kind = 'relation' ORDER BY term_id"
    )
    try:
        rows = connection.fetchAll(sql)
    finally:
        connection.close()
    return [dict(row) for row in rows]


def _ruleTransitivePredicates(store: Any, tenant: str) -> Set[str]:
    """从 ontology_rules 的已启用传递形状规则识别传递谓词（只读）。"""
    scope = TenantScope(str(tenant or "default").strip() or "default")
    connection = TenantConnection(store.connection, scope=scope)
    sql = (
        "SELECT head_predicate, body_json FROM ontology_rules WHERE "
        + tenantSqlPredicate() + " AND enabled = 1 ORDER BY rule_id"
    )
    try:
        rows = connection.fetchAll(sql)
    finally:
        connection.close()
    rows = [dict(row) for row in rows]
    found: Set[str] = set()
    for row in rows:
        head = str(row.get("head_predicate") or "").strip()
        if not head:
            continue
        try:
            body = json.loads(row.get("body_json") or "[]") or []
        except (TypeError, ValueError):
            continue
        atoms = [atom for atom in body if isinstance(atom, dict) and atom.get("atom")]
        if len(atoms) >= 2 and all(str(atom.get("atom")) == head for atom in atoms):
            found.add(head)
    return found


def _activeFacts(store: Any, agent: str, tenant: str) -> List[Dict[str, Any]]:
    scope = TenantScope(str(tenant or "default").strip() or "default")
    connection = TenantConnection(store.connection, scope=scope)
    currentClause, currentParams = KnowledgeFactStore.currentFactWhereNamed("f")
    sql = (
        "SELECT f.fact_id, f.subject_key, f.predicate_term_id, f.object_term"
        " FROM knowledge_facts f"
        " WHERE f.agent_id = :agentId AND f.record_kind = 'triple' AND "
        + currentClause + " AND " + tenantSqlPredicate("f")
        + " ORDER BY f.fact_id"
    )
    try:
        rows = connection.fetchAll(sql, {"agentId": agent, **currentParams})
    finally:
        connection.close()
    return [dict(row) for row in rows]


def _subjects(store: Any, agent: str, tenant: str) -> List[Dict[str, Any]]:
    scope = TenantScope(str(tenant or "default").strip() or "default")
    connection = TenantConnection(store.connection, scope=scope)
    sql = (
        "SELECT s.subject_key, s.canonical_label, s.normalized_label"
        " FROM knowledge_subjects s"
        " WHERE s.agent_id = :agentId AND s.status = 'active'"
        " AND (s.merged_into IS NULL OR s.merged_into = '') AND "
        + tenantSqlPredicate("s") + " ORDER BY s.subject_key"
    )
    try:
        rows = connection.fetchAll(sql, {"agentId": agent})
    finally:
        connection.close()
    return [dict(row) for row in rows]


def mineOntologyGaps(
    store: Any,
    tenantId: str = "default",
    agentId: str = "default",
    *,
    limit: int = 200,
) -> Dict[str, Any]:
    """只读外推并返回缺口报告；limit 必为正整数。"""
    cap = int(limit)
    if cap <= 0:
        raise ValueError("limit 必须为正整数，收到 %r" % limit)
    tenant = str(tenantId or "default")
    agent = str(agentId or "default")
    terms = _relationTerms(store, tenant)
    facts = _activeFacts(store, agent, tenant)
    subjects = _subjects(store, agent, tenant)

    labelOf: Dict[str, str] = {}
    labelToKey: Dict[str, str] = {}
    for row in subjects:
        key = str(row.get("subject_key") or "")
        if not key:
            continue
        label = str(row.get("canonical_label") or key)
        labelOf[key] = label
        normalized = str(row.get("normalized_label") or "").strip()
        if not normalized:
            normalized = normalizeLabel(label)
        if normalized:
            labelToKey[normalized] = key

    factsByPred: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    knownTriples: Set[Tuple[str, str, str]] = set()
    for fact in facts:
        subjectKey = str(fact.get("subject_key") or "")
        subjectLabel = labelOf.get(subjectKey, subjectKey)
        objectLabel = str(fact.get("object_term") or "")
        predicate = str(fact.get("predicate_term_id") or "")
        fact["subjectLabel"] = subjectLabel
        factsByPred[predicate].append(fact)
        knownTriples.add((normalizeLabel(subjectLabel), predicate,
                          normalizeLabel(objectLabel)))

    transitive = {str(term["term_id"]) for term in terms if term.get("transitive")}
    transitive |= _ruleTransitivePredicates(store, tenant)
    inverseOf = {str(term["term_id"]): str(term.get("inverse_of") or "")
                 for term in terms if str(term.get("inverse_of") or "").strip()}
    symmetric = {str(term["term_id"]) for term in terms if term.get("symmetric")}

    gaps: List[Dict[str, Any]] = []
    seenGapKeys: Set[Tuple[str, str, str]] = set()

    def _addGap(gap: Dict[str, Any]) -> None:
        key = (str(gap.get("predicate") or ""),
               normalizeLabel(gap.get("subjectLabel")),
               normalizeLabel(gap.get("objectLabel")))
        if key in seenGapKeys:
            return
        seenGapKeys.add(key)
        gaps.append(gap)

    # 1) 传递闭包缺口：独立 BFS（图只读自 facts；按最短路径给置信）
    for predicate in sorted(transitive):
        predFacts = factsByPred.get(predicate) or []
        if not predFacts:
            continue
        graph: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        for fact in predFacts:
            graph[str(fact["subject_key"])].append(
                (str(fact["object_term"]), str(fact["fact_id"])))
        for startKey in sorted(graph):
            startLabel = labelOf.get(startKey, startKey)
            startNorm = normalizeLabel(startLabel)
            queue: deque = deque()
            for objectLabel, factId in graph[startKey]:
                queue.append((objectLabel, [startLabel, objectLabel], [factId]))
            visited: Set[str] = set()
            while queue:
                objectLabel, path, sourceFactIds = queue.popleft()
                objectNorm = normalizeLabel(objectLabel)
                if not objectNorm or objectNorm == startNorm:
                    continue
                if objectNorm in visited:
                    continue
                visited.add(objectNorm)
                if (startNorm, predicate, objectNorm) not in knownTriples:
                    confidence = round(1.0 / max(len(sourceFactIds), 1), 4)
                    _addGap({
                        "gapType": "transitive_missing", "predicate": predicate,
                        "subjectKey": startKey, "subjectLabel": startLabel,
                        "objectLabel": objectLabel, "rule": "transitive",
                        "confidence": confidence,
                        "evidence": {"path": list(path),
                                     "sourceFactIds": list(sourceFactIds)},
                    })
                nextKey = labelToKey.get(objectNorm)
                if nextKey:
                    for nextObject, factId in graph.get(nextKey, ()):
                        queue.append((nextObject, path + [nextObject],
                                      sourceFactIds + [factId]))

    # 2) 逆关系缺口
    for predicate in sorted(inverseOf):
        inverse = inverseOf[predicate]
        for fact in factsByPred.get(predicate) or []:
            subjectLabel = str(fact["subjectLabel"])
            objectLabel = str(fact["object_term"])
            if (normalizeLabel(objectLabel), inverse,
                    normalizeLabel(subjectLabel)) in knownTriples:
                continue
            _addGap({
                "gapType": "inverse_missing", "predicate": inverse,
                "subjectKey": labelToKey.get(normalizeLabel(objectLabel), ""),
                "subjectLabel": objectLabel, "objectLabel": subjectLabel,
                "rule": "inverse", "confidence": 0.9,
                "evidence": {"sourceFactId": str(fact["fact_id"]),
                             "inverseOf": predicate},
            })

    # 3) 对称关系缺口
    for predicate in sorted(symmetric):
        for fact in factsByPred.get(predicate) or []:
            subjectLabel = str(fact["subjectLabel"])
            objectLabel = str(fact["object_term"])
            if (normalizeLabel(objectLabel), predicate,
                    normalizeLabel(subjectLabel)) in knownTriples:
                continue
            _addGap({
                "gapType": "symmetric_missing", "predicate": predicate,
                "subjectKey": labelToKey.get(normalizeLabel(objectLabel), ""),
                "subjectLabel": objectLabel, "objectLabel": subjectLabel,
                "rule": "symmetric", "confidence": 0.9,
                "evidence": {"sourceFactId": str(fact["fact_id"])},
            })

    gaps.sort(key=lambda gap: (
        -float(gap["confidence"]), str(gap["gapType"]),
        str(gap["predicate"]), str(gap["subjectLabel"]),
        str(gap["objectLabel"])))
    byType: Dict[str, int] = defaultdict(int)
    for gap in gaps:
        byType[str(gap["gapType"])] += 1
    return {
        "readOnly": True,
        "tenantId": tenant,
        "agentId": agent,
        "summary": {
            "facts": len(facts), "relations": len(terms),
            "subjects": len(labelOf), "gapCount": len(gaps),
            "returned": min(cap, len(gaps)),
            "truncated": len(gaps) > cap,
            "byType": dict(sorted(byType.items())),
        },
        "gaps": gaps[:cap],
    }


__all__ = ["mineOntologyGaps"]
