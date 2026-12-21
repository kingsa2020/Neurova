# -*- coding: utf-8 -*-
"""本体运营读数（UO-4）：使用榜 / 采纳率 / 缺口队列 / 带影响面建议。

只读为主：唯一写动作是 answerability 未命中事件（受既有 D-03
`NEUROVA_KB_MISS_CAPTURE` 默认关开关控制），且只写运营事件表
`ontology_answerability_misses`——不写事实、不改本体、不自动发布。

缺口队列复用既有检索脱靶表 `knowledge_alias_candidates`（D-03，按 pending
行 occurrences 累计）并与 answerability 未命中聚类合并，不新造第二套缺口语义；
建议只从已观测计数派生（频次 / 注入数 / 质量 findings），不编造百分比。
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.tenant_scope import tenant_sql_where
from neurova.core.time_utils import nowIso as _now

from ..foundation.knowledge_facts import normalizeLabel

_SCHEMA_V68_OPERATIONS_MISSES = """
CREATE TABLE IF NOT EXISTS ontology_answerability_misses (
    miss_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    agent_id TEXT NOT NULL DEFAULT 'default',
    question TEXT NOT NULL DEFAULT '',
    question_norm TEXT NOT NULL DEFAULT '',
    missing_json TEXT NOT NULL DEFAULT '[]',
    entities_json TEXT NOT NULL DEFAULT '[]',
    coverage REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_answerability_misses_scope
    ON ontology_answerability_misses(tenant_id, agent_id, question_norm, created_at);
"""


def _ensureTable(store: Any) -> None:
    from ..foundation.foundation_schema import applyTo

    with store._lock, store._conn:
        applyTo(store._conn)


def missCaptureEnabledForOperations() -> bool:
    """复用既有 D-03 脱靶捕获开关（默认关）；单一开关不另起第二枚。"""
    try:
        from neurova.agent.knowledge_retriever_adapter import missCaptureEnabled

        return bool(missCaptureEnabled())
    except Exception:  # noqa: BLE001 - 开关面不可用即按默认关
        return False


def recordAnswerabilityMiss(
    store: Any,
    question: str,
    assessment: Dict[str, Any],
    *,
    tenantId: str = "default",
    agentId: str = "default",
) -> Optional[str]:
    """未命中事件落库（默认关）：question + 缺失实体 + 覆盖度 + 租户/agent/时间。"""
    if not missCaptureEnabledForOperations():
        return None
    q = str(question or "").strip()[:2000]
    if not q or not isinstance(assessment, dict):
        return None
    entityRows = assessment.get("entities") or []
    missing: List[str] = []
    for row in entityRows:
        if isinstance(row, dict) and not row.get("matched"):
            entity = str(row.get("entity") or "").strip()
            if entity and entity not in missing:
                missing.append(entity)
    if not missing:
        return None
    norm = normalizeLabel(q)
    if not norm:
        return None
    try:
        coverage = float(assessment.get("coverage") or 0.0)
    except (TypeError, ValueError):
        coverage = 0.0
    missId = "oam_%s" % uuid.uuid4().hex[:12]
    _ensureTable(store)
    with store._lock, store._conn:
        store._conn.execute(
            "INSERT INTO ontology_answerability_misses"
            " (miss_id, tenant_id, agent_id, question, question_norm, missing_json,"
            "  entities_json, coverage, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (missId, str(tenantId or "default"), str(agentId or "default"), q, norm,
             json.dumps(missing[:20], ensure_ascii=False),
             json.dumps(entityRows[:20], ensure_ascii=False, default=str),
             coverage, _now()),
        )
    return missId


def _answerabilityGroups(store: Any, tenant: str, agent: str,
                         maxRows: int = 5000) -> List[Dict[str, Any]]:
    _ensureTable(store)
    clauses = ["tenant_id = ?"]
    params: List[Any] = [tenant]
    if agent:
        clauses.append("agent_id = ?")
        params.append(agent)
    sql = ("SELECT question, question_norm, missing_json, coverage, created_at"
           " FROM ontology_answerability_misses WHERE " + " AND ".join(clauses)
           + " ORDER BY created_at DESC, miss_id DESC LIMIT ?")
    params.append(max(1, int(maxRows)))
    rows = store.queryReadOnly(sql, tuple(params))
    groups: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        norm = str(row.get("question_norm") or "")
        if not norm:
            continue
        group = groups.setdefault(norm, {
            "query": str(row.get("question") or ""),
            "normalized_query": norm,
            "source": "answerability_miss",
            "occurrences": 0,
            "coverage_sum": 0.0,
            "missing": Counter(),
            "last_seen_at": "",
        })
        group["occurrences"] += 1
        group["coverage_sum"] += float(row.get("coverage") or 0.0)
        created = str(row.get("created_at") or "")
        if created > group["last_seen_at"]:
            group["last_seen_at"] = created
        try:
            missing = json.loads(row.get("missing_json") or "[]")
        except (TypeError, ValueError):
            missing = []
        for entity in missing or []:
            entity = str(entity or "").strip()
            if entity:
                group["missing"][entity] += 1
    out: List[Dict[str, Any]] = []
    for group in groups.values():
        occurrences = int(group["occurrences"])
        missingItems = [
            {"entity": entity, "count": count}
            for entity, count in sorted(
                group["missing"].items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        out.append({
            "query": group["query"],
            "normalized_query": group["normalized_query"],
            "source": "answerability_miss",
            "occurrences": occurrences,
            "last_seen_at": group["last_seen_at"],
            "avg_coverage": round(
                group["coverage_sum"] / occurrences, 4) if occurrences else 0.0,
            "missing_entities": missingItems[:10],
        })
    return out


def gapQueue(store: Any, tenantId: str = "default", agentId: str = "default",
             limit: int = 20) -> List[Dict[str, Any]]:
    """缺口队列：检索脱靶候选（既有 D-03 表）+ answerability 未命中，按频次聚类。"""
    tenant = str(tenantId or "default")
    agent = str(agentId or "default")
    entries = _answerabilityGroups(store, tenant, agent)
    candidates = store.listAliasCandidates(
        tenantId=tenant, status="pending", agentId=agent,
        limit=max(1, min(500, int(limit) * 10)),
    )
    for row in candidates:
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        entries.append({
            "query": str(row.get("raw_query") or ""),
            "normalized_query": str(row.get("normalized_query") or ""),
            "source": str(evidence.get("source") or "retrieval_miss"),
            "occurrences": int(row.get("occurrences") or 0),
            "last_seen_at": str(row.get("last_seen_at") or ""),
            "proposed_subject_key": row.get("proposed_subject_key"),
            "missing_entities": [],
        })
    entries.sort(key=lambda item: str(item.get("normalized_query") or ""))
    entries.sort(
        key=lambda item: (int(item.get("occurrences") or 0),
                          str(item.get("last_seen_at") or "")),
        reverse=True,
    )
    return entries[:max(1, int(limit))]


def _outcomeOf(fact: Dict[str, Any]) -> str:
    return str(fact.get("latest_adoption_outcome") or fact.get("adoption_outcome") or "")


def _sourceTypeOf(fact: Dict[str, Any]) -> str:
    qualifier = fact.get("qualifier") if isinstance(fact.get("qualifier"), dict) else {}
    profile = qualifier.get("_source_profile") \
        if isinstance(qualifier.get("_source_profile"), dict) else {}
    return str(profile.get("sourceType") or "")


def _summarizeFacts(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(rows)
    injectedTotal = sum(int(row.get("injected_count") or 0) for row in rows)
    injectedFacts = sum(1 for row in rows if int(row.get("injected_count") or 0) > 0)
    counts = {"success": 0, "failure": 0, "unevidenced": 0, "never_written": 0}
    for row in rows:
        outcome = _outcomeOf(row)
        if outcome in ("success", "failure", "unevidenced"):
            counts[outcome] += 1
        else:
            counts["never_written"] += 1
    evaluated = counts["success"] + counts["failure"]
    return {
        "fact_count": total,
        "injected_total": injectedTotal,
        "injected_fact_count": injectedFacts,
        "never_injected_count": total - injectedFacts,
        "never_injected_share": round((total - injectedFacts) / total, 4) if total else None,
        "outcome_success": counts["success"],
        "outcome_failure": counts["failure"],
        "outcome_unevidenced": counts["unevidenced"],
        "outcome_never_written": counts["never_written"],
        "adoption_rate": round(counts["success"] / evaluated, 4) if evaluated else None,
    }


def operationsReadout(store: Any, tenantId: str = "default",
                      agentId: str = "default", limit: int = 20) -> Dict[str, Any]:
    """管理员只读运营读数：使用榜/分类/来源 + 缺口队列 + 带影响面建议。"""
    from .quality import ontologyQualityReport
    from .term_registry import OntologyTermRegistry

    tenant = str(tenantId or "default")
    agent = str(agentId or "default")
    cap = max(1, int(limit))
    facts = store.searchableFacts(agentId=agent, tenantId=tenant)

    totals = store.usageMetrics(tenantId=tenant, agentId=agent)
    summary = _summarizeFacts(facts)
    usage = dict(totals)
    usage["injected_total"] = summary["injected_total"]
    usage["injected_fact_count"] = summary["injected_fact_count"]
    usage["adoption_rate"] = summary["adoption_rate"]

    registry = OntologyTermRegistry(store)
    termGroups: Dict[str, List[Dict[str, Any]]] = {}
    categoryGroups: Dict[str, List[Dict[str, Any]]] = {}
    sourceGroups: Dict[str, List[Dict[str, Any]]] = {}
    for fact in facts:
        termGroups.setdefault(str(fact.get("predicate_term_id") or ""), []).append(fact)
        categoryGroups.setdefault(str(fact.get("category") or ""), []).append(fact)
        sourceGroups.setdefault(_sourceTypeOf(fact), []).append(fact)

    byTerm: List[Dict[str, Any]] = []
    for termId, rows in termGroups.items():
        term = registry.term(termId, tenantId=tenant) or {} if termId else {}
        byTerm.append({
            "term_id": termId,
            "label": str(term.get("label") or termId),
            "namespace": str(term.get("namespace") or ""),
            **_summarizeFacts(rows),
        })
    byTerm.sort(key=lambda row: (-row["injected_total"], -row["fact_count"], row["term_id"]))

    byCategory = [
        {"category": category, **_summarizeFacts(rows)}
        for category, rows in categoryGroups.items()
    ]
    byCategory.sort(key=lambda row: (-row["injected_total"], -row["fact_count"],
                                     row["category"]))

    trustMap: Dict[str, Dict[str, Any]] = {}
    try:
        from ..foundation.source_profile import inferTrustBySource

        trustMap = inferTrustBySource(store, agentId=agent, tenantId=tenant)
    except Exception:  # noqa: BLE001 - 信任画像不可用不挡运营读数
        trustMap = {}
    bySource: List[Dict[str, Any]] = []
    for sourceType, rows in sourceGroups.items():
        entry = {"source_type": sourceType, **_summarizeFacts(rows)}
        if sourceType in trustMap:
            entry.update(trustMap[sourceType])
        bySource.append(entry)
    bySource.sort(key=lambda row: (-row["injected_total"], -row["fact_count"],
                                   row["source_type"]))

    def factBrief(fact: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "fact_id": str(fact.get("fact_id") or ""),
            "subject_key": str(fact.get("subject_key") or ""),
            "subject_label": str(fact.get("canonical_label") or ""),
            "predicate_term_id": str(fact.get("predicate_term_id") or ""),
            "object_term": str(fact.get("object_term") or ""),
            "content": str(fact.get("content") or "")[:200],
            "injected_count": int(fact.get("injected_count") or 0),
            "last_injected_at": str(fact.get("last_injected_at") or ""),
            "adoption_outcome": _outcomeOf(fact),
            "evidence_state": str(fact.get("evidence_state") or ""),
            "confidence": fact.get("confidence"),
            "category": str(fact.get("category") or ""),
            "source_type": _sourceTypeOf(fact),
        }

    topFacts = sorted(facts, key=lambda fact: str(fact.get("fact_id") or ""))
    topFacts.sort(
        key=lambda fact: (int(fact.get("injected_count") or 0),
                          str(fact.get("last_injected_at") or "")),
        reverse=True,
    )

    queue = gapQueue(store, tenantId=tenant, agentId=agent, limit=cap)
    suggestions: List[Dict[str, Any]] = []
    for item in queue[:5]:
        occurrences = int(item.get("occurrences") or 0)
        if occurrences <= 0:
            continue
        suggestions.append({
            "kind": "high_frequency_gap",
            "target": str(item.get("query") or ""),
            "source": str(item.get("source") or ""),
            "occurrences": occurrences,
            "missing_entities": item.get("missing_entities") or [],
            "impact_estimate": {"conversations": occurrences},
            "suggested_action": "补充受治理定义/术语或登记别名（人工审批，不自动写）",
        })
    lowAdoption = [
        fact for fact in facts
        if int(fact.get("injected_count") or 0) > 0 and _outcomeOf(fact) == "failure"
    ]
    lowAdoption.sort(key=lambda fact: str(fact.get("fact_id") or ""))
    lowAdoption.sort(key=lambda fact: int(fact.get("injected_count") or 0), reverse=True)
    for fact in lowAdoption[:5]:
        injected = int(fact.get("injected_count") or 0)
        suggestions.append({
            "kind": "low_adoption_fact",
            "target": str(fact.get("fact_id") or ""),
            "subject_key": str(fact.get("subject_key") or ""),
            "predicate_term_id": str(fact.get("predicate_term_id") or ""),
            "injected_count": injected,
            "impact_estimate": {"injections": injected},
            "suggested_action": "复核该事实（撤回/修订/校准来源可信度）",
        })
    quality: Dict[str, Any] = {}
    findings: List[Dict[str, Any]] = []
    try:
        quality = ontologyQualityReport(store, tenantId=tenant)
        findings = [
            finding for finding in (quality.get("findings") or [])
            if isinstance(finding, dict) and finding.get("severity") != "info"
        ]
    except Exception as exc:  # noqa: BLE001 - 质量报告失败如实留 warning，不挡其余读数
        quality = {"error": "%s: %s" % (type(exc).__name__, exc)}
    for finding in findings[:20]:
        suggestions.append({
            "kind": "quality_finding",
            "target": str(finding.get("target") or ""),
            "finding_kind": str(finding.get("kind") or ""),
            "severity": str(finding.get("severity") or ""),
            "message": str(finding.get("message") or ""),
            "impact_estimate": {"terms_flagged": 1},
            "suggested_action": "按质量报告修复术语（缺 label/孤儿/重复/悬空引用）",
        })

    return {
        "tenant_id": tenant,
        "agent_id": agent,
        "generated_at": _now(),
        "usage": usage,
        "by_term": byTerm[:cap],
        "by_category": byCategory[:cap],
        "by_source_type": bySource[:cap],
        "top_facts": [factBrief(fact) for fact in topFacts[:cap]],
        "gap_queue": queue,
        "suggestions": suggestions,
        "quality_metrics": quality.get("metrics") if isinstance(quality, dict) else None,
        **({"quality_error": quality.get("error")} if quality.get("error") else {}),
    }
