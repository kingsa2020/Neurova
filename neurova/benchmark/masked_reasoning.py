# -*- coding: utf-8 -*-
"""MIE-P0 掩码推理控制层：掩什么、用哪个算子、何时停、如何归因。

不新建推理器：deduce 复用 `proveGoal`，abduce 复用 `explainGoal`，
counterfact 复用 `FactExclusion` + `proveGoal`；analogize 是可选注入缝。
全部确定性、零 LLM；掩码只走读侧排除，不删生产事实。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from neurova.benchmark.ontology_completion import derivedClosure, summarizeCompletion


def _sortedForMask(facts: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """重要性优先、同重要性先掩低置信（不确定性优先）。"""
    return sorted(
        facts,
        key=lambda row: (
            -float(row.get("assertion_count") or 0),
            float(row.get("confidence") or 0.0),
            str(row.get("fact_id") or ""),
        ),
    )


def selectMaskedFacts(
    facts: Sequence[Mapping[str, Any]], ratio: float
) -> List[Mapping[str, Any]]:
    """按比例选掩码事实；0 不掩、1 全掩，顺序确定。"""
    ordered = _sortedForMask(facts)
    if not ordered:
        return []
    value = float(ratio)
    if value <= 0:
        return []
    if value >= 1:
        return ordered
    count = max(1, int(len(ordered) * value + 0.5))
    return ordered[:count]


def _factRefs(result: Mapping[str, Any]) -> set[str]:
    refs: set[str] = set()

    def _walk(steps: Any) -> None:
        for step in steps or []:
            if not isinstance(step, Mapping):
                continue
            for key in ("ref", "fact_id"):
                value = str(step.get(key) or "")
                if value:
                    refs.add(value)
            _walk(step.get("sub") or [])

    _walk(result.get("steps") or [])
    return refs


def _subjectLabel(store: Any, row: Mapping[str, Any]) -> str:
    label = str(row.get("canonical_label") or row.get("subject_label") or "")
    if label:
        return label
    subjectKey = str(row.get("subject_key") or "")
    if subjectKey and hasattr(store, "subjectFor"):
        subject = store.subjectFor(subjectKey) or {}
        return str(subject.get("canonical_label") or subjectKey)
    return subjectKey


def _exclusionFor(store: Any, factId: str):
    from neurova.knowledge.foundation.knowledge_facts import FactExclusion

    return FactExclusion.of({factId} | derivedClosure(store, [factId]))


def _exclusionForMany(store: Any, factIds: Sequence[str]):
    """一次掩码实验按“整批同时移除”处理：所有掩码事实与其派生闭包一起排。"""
    from neurova.knowledge.foundation.knowledge_facts import FactExclusion

    masked = {str(factId) for factId in factIds if str(factId)}
    return FactExclusion.of(masked | derivedClosure(store, masked))


def maskAndComplete(
    store: Any,
    maskedFacts: Sequence[Mapping[str, Any]],
    *,
    tenantId: str = "default",
    agentId: str = "default",
    analogyFn: Optional[Callable[[Mapping[str, str]], Optional[str]]] = None,
) -> Dict[str, Any]:
    """逐条掩码事实尝试补齐：deduce→abduce→analogize；如实报 unresolved。"""
    from neurova.knowledge.ontology.abduction import explainGoal
    from neurova.knowledge.ontology.backward_chaining import proveGoal

    before = store.factCount()
    exclusion = _exclusionForMany(
        store, [str(row.get("fact_id") or "") for row in maskedFacts]
    )
    excluded = set(exclusion.excludeFactIds)
    cases: List[Dict[str, Any]] = []
    for row in maskedFacts:
        factId = str(row.get("fact_id") or "")
        goal = {
            "subject": _subjectLabel(store, row),
            "predicate": str(row.get("predicate_term_id") or ""),
            "object": str(row.get("object_term") or ""),
        }
        proof = proveGoal(
            store, goal["subject"], goal["predicate"], goal["object"],
            tenantId=tenantId, agentId=agentId, exclusion=exclusion,
        )
        operator = "deduce"
        reconstructed = bool(proof.get("proved"))
        missing = list(proof.get("missing") or [])
        leaked = bool(_factRefs(proof) & excluded)
        if not reconstructed:
            explanation = explainGoal(
                store, goal["subject"], goal["predicate"], goal["object"],
                tenantId=tenantId, agentId=agentId, exclusion=exclusion,
            )
            operator = "abduce"
            reconstructed = bool(explanation.get("satisfied"))
            missing = list(explanation.get("missing") or [])
            leaked = bool(_factRefs(explanation) & excluded)
        if not reconstructed and analogyFn is not None:
            operator = "analogize"
            candidate = analogyFn(goal)
            reconstructed = str(candidate or "") == goal["object"]
            missing = []
        if not reconstructed:
            operator = "unresolved"
        cases.append({
            "factId": factId,
            "goal": goal,
            "operator": operator,
            "reconstructed": reconstructed,
            "leaked": leaked,
            "missing": missing,
            "confidence": "deterministic" if reconstructed else "unevidenced",
            "expected": [goal["object"]] if goal["object"] else [],
            "derived": [goal["object"]] if reconstructed else [],
            "missingPremise": not reconstructed,
        })
    metrics = summarizeCompletion(cases)
    after = store.factCount()
    return {
        "maskedCount": len(maskedFacts),
        "cases": cases,
        "metrics": metrics,
        "readonly": {"before": before, "after": after, "written": after != before},
    }


def necessaryPremises(
    store: Any,
    goal: Mapping[str, str],
    premiseIds: Sequence[str],
    *,
    tenantId: str = "default",
    agentId: str = "default",
) -> Dict[str, Any]:
    """反事实归因：去掉某前提（及其派生闭包）结论不成立 ⇒ 必要前提。"""
    from neurova.knowledge.ontology.backward_chaining import proveGoal

    subject = str(goal.get("subject") or "")
    predicate = str(goal.get("predicate") or "")
    obj = str(goal.get("object") or "")
    base = proveGoal(
        store, subject, predicate, obj, tenantId=tenantId, agentId=agentId
    )
    if not base.get("proved"):
        return {
            "proved": False,
            "necessary": [],
            "checked": [],
            "premiseCount": len(premiseIds),
            "reason": "goal_not_proven",
        }
    necessary: List[str] = []
    checked: List[str] = []
    for premiseId in premiseIds:
        pid = str(premiseId or "")
        if not pid:
            continue
        checked.append(pid)
        result = proveGoal(
            store, subject, predicate, obj,
            tenantId=tenantId, agentId=agentId,
            exclusion=_exclusionFor(store, pid),
        )
        if not result.get("proved"):
            necessary.append(pid)
    return {
        "proved": True,
        "necessary": necessary,
        "checked": checked,
        "premiseCount": len(premiseIds),
    }


def iterateInference(
    goals: Sequence[str],
    infer: Callable[[str], Mapping[str, Any]],
    *,
    budget: int = 3,
) -> Dict[str, Any]:
    """补全→标记未解→再补全；每轮只重试未解决目标，无新增即停。"""
    pending = list(dict.fromkeys(str(goal) for goal in goals if str(goal)))
    inferred: List[str] = []
    unresolved: List[Dict[str, str]] = []
    rounds = 0
    for _ in range(max(1, int(budget))):
        if not pending:
            break
        rounds += 1
        newFacts: List[str] = []
        nextPending: List[str] = []
        lastReasons: Dict[str, str] = {}
        for goal in pending:
            result = infer(goal) or {}
            fact = str(result.get("fact") or "")
            if result.get("proved") and fact:
                if fact not in inferred:
                    inferred.append(fact)
                    newFacts.append(fact)
                continue
            nextPending.append(goal)
            lastReasons[goal] = str(result.get("reason") or "no_rule")
        unresolved = [
            {"goal": goal, "reason": lastReasons.get(goal, "no_rule")}
            for goal in nextPending
        ]
        pending = nextPending
        if not newFacts:
            break
    if pending:
        unresolved = [
            {"goal": goal, "reason": "budget"} for goal in pending
        ]
    return {
        "inferred": inferred,
        "unresolved": unresolved,
        "rounds": rounds,
        "budget": int(budget),
    }
