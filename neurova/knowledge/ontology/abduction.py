"""溯因反向搜索（specs/2026-11-12 §10 W9，D9 四职能面之一）。

目标三元组→匹配 head 的规则→body 原子递归展开为子目标→已有事实满足或
继续展开，产出解释树（规则引用＋事实引用＋缺失前提清单）。**只读不写事实**
——解释是候选不是断言（与 admission"抽取只当候选"同构）；复用规则表单源，
不建第二规则存储。深度与候选数上限具名常量，超限显式截断声明。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.core.tenant_scope import tenant_sql_where
from ..foundation.knowledge_facts import FactExclusion, KnowledgeFactStore

logger = get_logger(__name__)

#: 溯因展开深度上限（超限显式截断声明）
MAX_ABDUCTION_DEPTH = 6

#: 解释树候选上限
MAX_ABDUCTION_BRANCHES = 50


def _factsFor(store: Any, agentId: str, predicate: str,
              subjectKey: str = "", objectTerm: str = "",
              tenantId: str = "default",
              exclusion: Optional[FactExclusion] = None) -> List[Dict[str, Any]]:
    factTenantClause, factTenantParams = tenant_sql_where(tenantId, alias="f")
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    sql = ("SELECT f.fact_id, s.canonical_label AS subject_label,"
           " f.predicate_term_id, f.object_term FROM knowledge_facts f"
           " JOIN knowledge_subjects s ON s.subject_key = f.subject_key"
           " WHERE f.agent_id = ? AND %s"
           " AND f.predicate_term_id = ? AND %s"
           " AND f.record_kind = 'triple'" % (factTenantClause, currentClause))
    params: List[Any] = [agentId, *factTenantParams, predicate, *currentParams]
    if subjectKey:
        sql += " AND f.subject_key = ?"
        params.append(subjectKey)
    if objectTerm:
        sql += " AND f.object_term = ?"
        params.append(objectTerm)
    if exclusion is not None:
        exclusionClause, exclusionParams = exclusion.whereClause("f")
        if exclusionClause:
            sql += " AND " + exclusionClause
            params.extend(exclusionParams)
    sql += " LIMIT 200"
    with store._lock:
        rows = store._conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def _proofSteps(store: Any, nodes: List[Dict[str, Any]], *,
                depth: int, path: List[str]) -> List[Dict[str, Any]]:
    """把 proveGoal 的嵌套证明树摊平成解释步（保留 rule/fact 引用）。"""
    steps: List[Dict[str, Any]] = []
    for node in nodes or []:
        kind = str(node.get("kind") or "")
        if kind == "rule":
            ruleId = str(node.get("ref") or "")
            nextPath = path + [ruleId]
            steps.append({"kind": "rule", "rule_id": ruleId,
                          "depth": depth, "path": " → ".join(nextPath)})
            steps.extend(_proofSteps(
                store, node.get("sub") or [], depth=max(0, depth - 1),
                path=nextPath))
        elif kind == "fact":
            ref = str(node.get("ref") or "")
            row = store.fact(ref) or {}
            subjectKey = str(row.get("subject_key") or "")
            subjectRow = store.subjectFor(subjectKey) if subjectKey else None
            label = str((subjectRow or {}).get("canonical_label") or subjectKey)
            steps.append({
                "kind": "fact", "fact_id": ref, "subject": label,
                "predicate": str(row.get("predicate_term_id") or ""),
                "object": str(row.get("object_term") or ""),
                "depth": depth, "path": " → ".join(path),
            })
    return steps


def explainGoal(store: Any, subjectLabel: str, predicate: str, objectTerm: str,
                agentId: str = "default", tenantId: str = "default",
                maxDepth: int = MAX_ABDUCTION_DEPTH,
                maxBranches: int = MAX_ABDUCTION_BRANCHES,
                exclusion: Optional[FactExclusion] = None) -> Dict[str, Any]:
    """目标解释：直接事实命中（satisfied）或规则展开（树）或缺失前提清单。"""
    from .rule_engine import ForwardChainingEngine

    engine = ForwardChainingEngine(store)
    key = store.resolveSubjectKey(agentId, subjectLabel, tenantId=tenantId) \
        if hasattr(store, "resolveSubjectKey") else ""
    row = None
    with store._lock:
        goalClause, goalParams = tenant_sql_where(tenantId)
        row = store._conn.execute(
            "SELECT subject_key FROM knowledge_subjects"
            " WHERE agent_id = ? AND %s AND normalized_label = ?"
            " AND status = 'active'" % goalClause,
            (agentId, *goalParams, str(subjectLabel or "").strip().casefold())).fetchone()
    subjectKey = str(row["subject_key"]) if row is not None else ""

    steps: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    visited: set = set()
    counters = {"branches": 0}

    def _expand(subject: str, subPredicate: str, obj: str,
                depth: int, path: List[str]) -> bool:
        """返回该子目标是否可满足（事实或规则展开）。"""
        if counters["branches"] >= maxBranches:
            missing.append({"subject": subject, "predicate": subPredicate,
                            "object": obj, "reason": "分支上限截断"})
            return False
        counters["branches"] += 1
        if depth <= 0:
            missing.append({"subject": subject, "predicate": subPredicate,
                            "object": obj, "reason": "深度上限截断"})
            return False
        subKey = ""
        row = None
        with store._lock:
            subClause, subParams = tenant_sql_where(tenantId)
            row = store._conn.execute(
                "SELECT subject_key FROM knowledge_subjects"
                " WHERE agent_id = ? AND %s AND canonical_label = ?"
                " AND status = 'active'" % subClause,
                (agentId, *subParams, subject)).fetchone()
        subKey = str(row["subject_key"]) if row is not None else ""

        # ① 已有事实直接满足
        facts = _factsFor(store, agentId, subPredicate,
                          subjectKey=subKey, objectTerm=obj or "", tenantId=tenantId,
                          exclusion=exclusion)
        if facts:
            for f in facts:
                steps.append({"kind": "fact", "fact_id": f["fact_id"],
                              "subject": f["subject_label"],
                              "predicate": f["predicate_term_id"],
                              "object": f["object_term"],
                              "depth": depth, "path": " → ".join(path + [subPredicate])})
            return True

        # ② 规则展开（head 匹配该子目标谓词）
        node = (subject, subPredicate, obj)
        if node in visited:
            missing.append({"subject": subject, "predicate": subPredicate,
                            "object": obj, "reason": "环截断"})
            return False
        visited.add(node)
        satisfiedByRule = False
        matchedAnyRule = False
        for rule in engine.rules(tenantId=tenantId):
            if str(rule.get("head_predicate")) != subPredicate:
                continue
            matchedAnyRule = True
            counters["branches"] += 1
            if counters["branches"] >= maxBranches:
                break
            bodyAtoms = rule.get("body") or []
            branch: List[Dict[str, Any]] = [{
                "kind": "rule", "rule_id": rule["rule_id"],
                "depth": depth, "path": " → ".join(path + [subPredicate])}]
            allOk = True
            subMissing: List[Dict[str, Any]] = []
            for atom in bodyAtoms:
                atomPredicate = str(atom.get("predicate") or atom.get("atom") or "")
                if not atomPredicate:
                    continue
                atomSubject = subject if atom.get("subject") == rule.get("head_subject_var", "S") \
                    else str(atom.get("subject") or "")
                atomObject = obj if atom.get("object") == rule.get("head_object_var", "O") \
                    else str(atom.get("object") or "")
                subOk = _expand(atomSubject, atomPredicate, atomObject,
                                depth - 1, path + [rule["rule_id"]])
                if not subOk:
                    allOk = False
                    subMissing.append({
                        "subject": atomSubject, "predicate": atomPredicate,
                        "object": atomObject, "rule_id": rule["rule_id"],
                        "reason": "子目标不可满足"})
                    break
                branch.extend([s for s in steps
                               if s.get("path", "").startswith(
                                   " → ".join(path + [rule["rule_id"]]))])
            if allOk:
                satisfiedByRule = True
                steps.extend(branch)
            else:
                missing.extend(subMissing)
        if not matchedAnyRule:
            missing.append({"subject": subject, "predicate": subPredicate,
                            "object": obj, "reason": "无规则可展开且无事实"})
        return satisfiedByRule

    satisfied = _expand(subjectLabel, predicate, objectTerm, maxDepth,
                        [subjectLabel])
    if not satisfied and not steps and maxDepth > 0:
        # 简易展开不做中间变元合一；失败时交给多路径合一的证明器兜底。
        from .backward_chaining import proveGoal

        proof = proveGoal(
            store, subjectLabel, predicate, objectTerm,
            tenantId=tenantId, agentId=agentId, maxDepth=maxDepth,
            exclusion=exclusion,
        )
        if proof.get("proved"):
            steps = _proofSteps(
                store, proof.get("steps") or [], depth=maxDepth, path=[predicate]
            )
            missing = []
            satisfied = True
    return {
        "goal": {"subject": subjectLabel, "predicate": predicate,
                 "object": objectTerm},
        "satisfied": satisfied or bool(steps),
        "steps": steps[:MAX_ABDUCTION_BRANCHES],
        "missing": missing[:MAX_ABDUCTION_BRANCHES],
        "max_depth": maxDepth,
        "branches_used": counters["branches"],
    }
