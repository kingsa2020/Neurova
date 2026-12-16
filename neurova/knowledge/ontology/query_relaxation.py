# -*- coding: utf-8 -*-
"""AK-3 查询无结果时的松弛阶梯（GEN 父链 / SIB 兄弟，只读）。

只由显式调用触发（REST/MCP 新读面），既有查询不自动回落。语义：
- 精确步：按 predicate/concept/subject 组合取当前窗口 triple 事实；
- `onlyIfEmpty=True` 且精确有行 → 直接返回，不计算松弛；
- GEN：谓词沿 ancestorTermIds 逐级泛化；概念沿 descendantTermIds 找更具体类型
  （Neurova 事实按 type_term_id 精确挂类型，泛指概念需向下展开才命中实例）；
- SIB：同父同 kind 的兄弟术语横向放松（按 term_id 排序、上限 MAX_RELAX_SIBLINGS）；
- 每步带 kind/step/changed/from/to/similarity/hit/rows/count；
- 相似度确定性阶梯：exact 1.0、GEN 第 k 步 1/(1+k)、SIB 0.5；
- 只读：无写、无 admission、无 LLM；行数每步上限 MAX_RELAX_ROWS、步数上限
  MAX_RELAX_STEPS；租户/agent 隔离沿用 currentFactWhere/tenant_sql_where 单源。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.tenant_scope import tenant_sql_where

MAX_RELAX_STEPS = 3
MAX_RELAX_ROWS = 50
MAX_RELAX_SIBLINGS = 5
SIB_SIMILARITY = 0.5


def _genSimilarity(step: int) -> float:
    return round(1.0 / (1.0 + float(step)), 4)


def _fetchFacts(store: Any, *, agentId: str, tenantId: str,
                predicateTermId: str = "", conceptTermId: str = "",
                subjectKey: str = "", limit: int = MAX_RELAX_ROWS) -> List[Dict[str, Any]]:
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    if predicateTermId and not conceptTermId and not subjectKey:
        return store.factsByPredicate(
            agentId, predicateTermId, tenantId=tenantId, limit=limit)
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(
        str(tenantId or "default"), alias="f")
    sql = ("SELECT f.*, s.canonical_label FROM knowledge_facts f"
           " LEFT JOIN knowledge_subjects s ON s.subject_key = f.subject_key"
           "  AND s.agent_id = f.agent_id AND s.tenant_id = f.tenant_id"
           " WHERE f.agent_id = ? AND %s AND %s AND f.record_kind = 'triple'"
           % (currentClause, tenantClause))
    params: List[Any] = [agentId, *currentParams, *tenantParams]
    if predicateTermId:
        sql += " AND f.predicate_term_id = ?"
        params.append(predicateTermId)
    if subjectKey:
        sql += " AND f.subject_key = ?"
        params.append(subjectKey)
    if conceptTermId:
        sql += " AND s.type_term_id = ? AND s.status = 'active'"
        params.append(conceptTermId)
    sql += " ORDER BY f.recorded_at DESC, f.rowid DESC LIMIT ?"
    params.append(max(1, int(limit)))
    with store._lock:
        rows = store._conn.execute(sql, params).fetchall()
    return [store._hydrate(r) for r in rows]


def _rowsFor(store: Any, *, agentId: str, tenantId: str,
             predicateTermId: str = "", conceptTermId: str = "",
             subjectKey: str = "", limit: int = MAX_RELAX_ROWS) -> tuple:
    rows = _fetchFacts(
        store, agentId=agentId, tenantId=tenantId,
        predicateTermId=predicateTermId, conceptTermId=conceptTermId,
        subjectKey=subjectKey, limit=limit + 1)
    truncated = len(rows) > limit
    return rows[:limit], truncated


def _step(kind: str, step: int, changed: str, fromTerm: str, toTerm: str,
          similarity: float, rows: List[Dict[str, Any]], truncated: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "kind": kind, "step": step, "changed": changed,
        "from": fromTerm, "to": toTerm, "similarity": similarity,
        "rows": rows, "count": len(rows), "hit": bool(rows),
    }
    if truncated:
        out["truncated"] = True
    return out


def relaxFactQuery(store: Any, *, agentId: str = "default",
                   tenantId: str = "default",
                   predicateTermId: str = "", conceptTermId: str = "",
                   subjectKey: str = "", maxSteps: int = MAX_RELAX_STEPS,
                   onlyIfEmpty: bool = True) -> Dict[str, Any]:
    """精确查无结果时的松弛阶梯（只读）；未登记术语抛 ValueError（不猜不造）。"""
    from .term_registry import OntologyTermRegistry

    pred = str(predicateTermId or "").strip()
    concept = str(conceptTermId or "").strip()
    subject = str(subjectKey or "").strip()
    if not pred and not concept:
        raise ValueError("至少一个 predicateTermId / conceptTermId 必填")
    registry = OntologyTermRegistry(store)
    if pred and registry.term(pred, tenantId=tenantId) is None:
        raise ValueError("术语未登记: %s" % pred)
    if concept and registry.term(concept, tenantId=tenantId) is None:
        raise ValueError("术语未登记: %s" % concept)
    try:
        stepLimit = int(maxSteps)
    except (TypeError, ValueError):
        stepLimit = MAX_RELAX_STEPS
    stepLimit = max(0, min(stepLimit, MAX_RELAX_STEPS))
    baseTerm = pred or concept

    exactRows, exactTruncated = _rowsFor(
        store, agentId=agentId, tenantId=tenantId,
        predicateTermId=pred, conceptTermId=concept, subjectKey=subject)
    result: Dict[str, Any] = {
        "query": {"predicateTermId": pred, "conceptTermId": concept,
                  "subjectKey": subject, "maxSteps": stepLimit},
        "exact": {"rows": exactRows, "count": len(exactRows),
                  "truncated": exactTruncated},
        "relaxed": [], "relaxed_applied": False,
        "truncated": bool(exactTruncated),
    }
    if onlyIfEmpty and exactRows:
        return result

    steps: List[Dict[str, Any]] = []
    stepNo = 0
    if stepLimit > 0:
        if pred:
            ancestors = registry.ancestorTermIds(pred, tenantId=tenantId)
            for ancestor in ancestors[:stepLimit]:
                stepNo += 1
                rows, truncated = _rowsFor(
                    store, agentId=agentId, tenantId=tenantId,
                    predicateTermId=ancestor, conceptTermId=concept,
                    subjectKey=subject)
                steps.append(_step(
                    "GEN", stepNo, "predicateTermId", pred, ancestor,
                    _genSimilarity(stepNo), rows, truncated))
        else:
            descendants = registry.descendantTermIds(
                concept, tenantId=tenantId, maxCount=MAX_RELAX_SIBLINGS + stepLimit)
            for descendant in descendants[:stepLimit]:
                stepNo += 1
                rows, truncated = _rowsFor(
                    store, agentId=agentId, tenantId=tenantId,
                    predicateTermId=pred, conceptTermId=descendant,
                    subjectKey=subject)
                steps.append(_step(
                    "GEN", stepNo, "conceptTermId", concept, descendant,
                    _genSimilarity(stepNo), rows, truncated))

        base = registry.term(baseTerm, tenantId=tenantId) or {}
        parentId = str(base.get("parent_term_id") or "")
        baseKind = str(base.get("kind") or "")
        if parentId:
            siblings = sorted(
                str(t["term_id"]) for t in registry.terms(tenantId=tenantId)
                if str(t.get("parent_term_id") or "") == parentId
                and str(t.get("kind") or "") == baseKind
                and str(t["term_id"]) != baseTerm)
            for sibling in siblings[:MAX_RELAX_SIBLINGS]:
                stepNo += 1
                changed = "predicateTermId" if pred else "conceptTermId"
                if pred:
                    rows, truncated = _rowsFor(
                        store, agentId=agentId, tenantId=tenantId,
                        predicateTermId=sibling, conceptTermId=concept,
                        subjectKey=subject)
                else:
                    rows, truncated = _rowsFor(
                        store, agentId=agentId, tenantId=tenantId,
                        predicateTermId=pred, conceptTermId=sibling,
                        subjectKey=subject)
                steps.append(_step(
                    "SIB", stepNo, changed, baseTerm, sibling,
                    SIB_SIMILARITY, rows, truncated))

    result["relaxed"] = steps
    result["relaxed_applied"] = any(s["hit"] for s in steps)
    result["truncated"] = bool(result["truncated"] or any(
        s.get("truncated") for s in steps))
    return result
