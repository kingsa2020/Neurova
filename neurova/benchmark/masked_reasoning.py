# -*- coding: utf-8 -*-
"""MIE-P0 掩码推理控制层：掩什么、用哪个算子、何时停、如何归因。

不新建推理器：deduce 复用 `proveGoal`，abduce 复用 `explainGoal`，
counterfact 复用 `FactExclusion` + `proveGoal`；analogize 是可选注入缝。
全部确定性、零 LLM；掩码只走读侧排除，不删生产事实。

U6 起补两件事：归因指标（precision/recall/F1，无标注如实 `unevidenced`）
与矛盾计数（复用 `KnowledgeConflictJudge.detect`，不另造检测器）；推理结果
可显式落 `inference_ledger`——只记报告，不改事实。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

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


def premiseRefs(result: Mapping[str, Any]) -> List[str]:
    """证明/解释树里的事实前提（只收 kind=fact，不把 rule_id 当前提）。"""
    refs: List[str] = []

    def _walk(steps: Any) -> None:
        for step in steps or []:
            if not isinstance(step, Mapping):
                continue
            if str(step.get("kind") or "") == "fact":
                value = str(step.get("ref") or step.get("fact_id") or "")
                if value:
                    refs.append(value)
            _walk(step.get("sub") or [])

    _walk(result.get("steps") or [])
    return sorted(set(refs))


def _ratio(numerator: int, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 4) if denominator else None


def _prfReading(
    truePositives: int,
    falsePositives: int,
    falseNegatives: int,
    *,
    basis: str,
    expectedCount: int,
    derivedCount: int,
) -> Dict[str, Any]:
    """P/R/F1 的唯一计算口径；无期望标注时整块 `unevidenced`，不拿 0 冒充。"""
    if not expectedCount:
        return {
            "state": "unevidenced",
            "precision": None,
            "recall": None,
            "f1": None,
            "basis": basis,
            "expectedCount": 0,
            "derivedCount": derivedCount,
            "truePositives": 0,
        }
    precision = _ratio(truePositives, truePositives + falsePositives)
    recall = _ratio(truePositives, truePositives + falseNegatives)
    if precision is not None and recall and (precision + recall):
        f1: Optional[float] = round(
            2 * precision * recall / (precision + recall), 4)
    else:
        f1 = 0.0
    return {
        "state": "measured",
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "basis": basis,
        "expectedCount": expectedCount,
        "derivedCount": derivedCount,
        "truePositives": truePositives,
    }


def attributionMetrics(
    expected: Iterable[str], derived: Iterable[str], *, basis: str = ""
) -> Dict[str, Any]:
    """单目标 P/R/F1：expected 是标注答案，derived 是实际归因结果。"""
    expectedSet = {str(value) for value in (expected or ()) if str(value)}
    derivedSet = {str(value) for value in (derived or ()) if str(value)}
    return _prfReading(
        len(expectedSet & derivedSet),
        len(derivedSet - expectedSet),
        len(expectedSet - derivedSet),
        basis=basis,
        expectedCount=len(expectedSet),
        derivedCount=len(derivedSet),
    )


def completionAttribution(
    cases: Sequence[Mapping[str, Any]], *, basis: str = "masked_expected_vs_derived"
) -> Dict[str, Any]:
    """掩码补全的 micro P/R/F1：逐 case 计 tp/fp/fn，避免同答案跨 case 并集失真。"""
    truePositives = falsePositives = falseNegatives = 0
    expectedCount = derivedCount = 0
    for case in cases:
        expected = {str(value) for value in (case.get("expected") or ()) if str(value)}
        derived = {str(value) for value in (case.get("derived") or ()) if str(value)}
        truePositives += len(expected & derived)
        falsePositives += len(derived - expected)
        falseNegatives += len(expected - derived)
        expectedCount += len(expected)
        derivedCount += len(derived)
    return _prfReading(
        truePositives,
        falsePositives,
        falseNegatives,
        basis=basis,
        expectedCount=expectedCount,
        derivedCount=derivedCount,
    )


def contradictionReadout(
    store: Any,
    goals: Sequence[Mapping[str, Any]],
    *,
    tenantId: str = "default",
    agentId: str = "default",
) -> Dict[str, Any]:
    """掩码/补全范围内发现的冲突数（只读复用冲突裁决器，不另造检测器）。"""
    if not hasattr(store, "candidateFactsForConflict"):
        return {"count": 0, "basis": "unsupported_store", "scannedSlots": 0}
    from neurova.knowledge.foundation.conflict_judge import KnowledgeConflictJudge

    judge = KnowledgeConflictJudge(store)
    slots: Dict[tuple, tuple] = {}
    for goal in goals or ():
        subject = str(goal.get("subject") or "")
        predicate = str(goal.get("predicate") or "")
        if not subject or not predicate:
            continue
        subjectKey = ""
        if hasattr(store, "resolveSubjectKey"):
            subjectKey = str(store.resolveSubjectKey(
                agentId, subject, tenantId=tenantId) or "")
        key = (subjectKey or subject.casefold(), predicate)
        slots.setdefault(key, (subject, predicate))
    count = sum(
        len(judge.detect(subject, predicate, tenantId=tenantId))
        for subject, predicate in slots.values()
    )
    return {
        "count": count,
        "basis": "knowledgeConflictJudge.detect",
        "scannedSlots": len(slots),
    }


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


def _recordReport(
    ledger: Optional[Any],
    record: Optional[bool],
    *,
    operator: str,
    goal: Any,
    result: Any,
    agentId: str,
    tenantId: str,
) -> Optional[Dict[str, Any]]:
    """唯一落账口：ledger 缺省即不写；record=True 缺 ledger 显式拒。"""
    if ledger is None:
        if record:
            raise ValueError("record=True 需要传入 ledger（推理报告无处落账）")
        return None
    if record is False:
        return None
    return ledger.recordReport(
        agentId=agentId,
        tenantId=tenantId,
        operator=operator,
        goal=goal,
        result=result,
    )


def maskAndComplete(
    store: Any,
    maskedFacts: Sequence[Mapping[str, Any]],
    *,
    tenantId: str = "default",
    agentId: str = "default",
    analogyFn: Optional[Callable[[Mapping[str, str]], Optional[str]]] = None,
    ledger: Optional[Any] = None,
    record: Optional[bool] = None,
) -> Dict[str, Any]:
    """逐条掩码事实尝试补齐：deduce→abduce→analogize；如实报 unresolved。

    `ledger` 缺省＝零写入（现有只读行为逐字节不变）；传入后每 case 落一条
    推理报告（operator 取 deduce/abduce/analogize/unresolved）。
    """
    from neurova.knowledge.ontology.abduction import explainGoal
    from neurova.knowledge.ontology.backward_chaining import proveGoal

    if ledger is None and record:
        raise ValueError("record=True 需要传入 ledger（推理报告无处落账）")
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
        steps = list(proof.get("steps") or [])
        leaked = bool(_factRefs(proof) & excluded)
        if not reconstructed:
            explanation = explainGoal(
                store, goal["subject"], goal["predicate"], goal["object"],
                tenantId=tenantId, agentId=agentId, exclusion=exclusion,
            )
            operator = "abduce"
            reconstructed = bool(explanation.get("satisfied"))
            missing = list(explanation.get("missing") or [])
            steps = list(explanation.get("steps") or [])
            leaked = bool(_factRefs(explanation) & excluded)
        if not reconstructed and analogyFn is not None:
            operator = "analogize"
            candidate = analogyFn(goal)
            reconstructed = str(candidate or "") == goal["object"]
            missing = []
            steps = []
        if not reconstructed:
            operator = "unresolved"
        cases.append({
            "factId": factId,
            "goal": goal,
            "operator": operator,
            "reconstructed": reconstructed,
            "leaked": leaked,
            "missing": missing,
            "steps": steps,
            "premises": premiseRefs({"steps": steps}),
            "confidence": "deterministic" if reconstructed else "unevidenced",
            "expected": [goal["object"]] if goal["object"] else [],
            "derived": [goal["object"]] if reconstructed else [],
            "missingPremise": not reconstructed,
        })
    metrics = summarizeCompletion(cases)
    attribution = completionAttribution(cases)
    contradictions = contradictionReadout(
        store, [case["goal"] for case in cases],
        tenantId=tenantId, agentId=agentId,
    )
    recordedIds: List[str] = []
    if ledger is not None and record is not False:
        for case in cases:
            row = _recordReport(
                ledger, record,
                operator=str(case["operator"]),
                goal=case["goal"],
                result=case,
                agentId=agentId,
                tenantId=tenantId,
            )
            if row is not None:
                recordedIds.append(str(row["report_id"]))
    after = store.factCount()
    report = {
        "maskedCount": len(maskedFacts),
        "cases": cases,
        "metrics": metrics,
        "attribution": attribution,
        "contradictions": contradictions,
        "readonly": {"before": before, "after": after, "written": after != before},
    }
    if ledger is not None and record is not False:
        report["ledger"] = {
            "recorded": len(recordedIds),
            "reportIds": recordedIds,
        }
    return report


def necessaryPremises(
    store: Any,
    goal: Mapping[str, str],
    premiseIds: Sequence[str],
    *,
    tenantId: str = "default",
    agentId: str = "default",
    annotated: Optional[Sequence[str]] = None,
    ledger: Optional[Any] = None,
    record: Optional[bool] = None,
) -> Dict[str, Any]:
    """反事实归因：去掉某前提（及其派生闭包）结论不成立 ⇒ 必要前提。

    `annotated` 是人工/规则标注的必要前提；缺省（None）时归因指标如实报
    `unevidenced`，不用 0 分冒充。`ledger` 缺省零写入，传入后落一条
    operator=counterfact 的推理报告。
    """
    from neurova.knowledge.ontology.backward_chaining import proveGoal

    if ledger is None and record:
        raise ValueError("record=True 需要传入 ledger（推理报告无处落账）")
    subject = str(goal.get("subject") or "")
    predicate = str(goal.get("predicate") or "")
    obj = str(goal.get("object") or "")
    base = proveGoal(
        store, subject, predicate, obj, tenantId=tenantId, agentId=agentId
    )
    if not base.get("proved"):
        report = {
            "proved": False,
            "necessary": [],
            "checked": [],
            "premiseCount": len(premiseIds),
            "reason": "goal_not_proven",
            "attribution": attributionMetrics(
                [], [], basis="goal_not_proven"),
            "contradictions": contradictionReadout(
                store, [goal], tenantId=tenantId, agentId=agentId),
        }
    else:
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
        annotatedIds = None if annotated is None else [
            str(value) for value in annotated if str(value)
        ]
        report = {
            "proved": True,
            "necessary": necessary,
            "checked": checked,
            "premiseCount": len(premiseIds),
            "attribution": attributionMetrics(
                annotatedIds or [],
                necessary,
                basis="annotated_premises" if annotatedIds is not None else "no_annotation",
            ),
            "contradictions": contradictionReadout(
                store, [goal], tenantId=tenantId, agentId=agentId),
        }
    if ledger is not None and record is not False:
        row = _recordReport(
            ledger, record,
            operator="counterfact",
            goal={"subject": subject, "predicate": predicate, "object": obj},
            result=report,
            agentId=agentId,
            tenantId=tenantId,
        )
        if row is not None:
            report["ledger"] = {
                "recorded": 1,
                "reportIds": [str(row["report_id"])],
            }
    return report


def iterateInference(
    goals: Sequence[str],
    infer: Callable[[str], Mapping[str, Any]],
    *,
    budget: int = 3,
    tenantId: str = "default",
    agentId: str = "default",
    ledger: Optional[Any] = None,
    record: Optional[bool] = None,
) -> Dict[str, Any]:
    """补全→标记未解→再补全；每轮只重试未解决目标，无新增即停。

    `ledger` 缺省零写入；传入后把本次迭代报告落一条 operator=iterateInference。
    """
    if ledger is None and record:
        raise ValueError("record=True 需要传入 ledger（推理报告无处落账）")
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
    report = {
        "inferred": inferred,
        "unresolved": unresolved,
        "rounds": rounds,
        "budget": int(budget),
    }
    if ledger is not None and record is not False:
        row = _recordReport(
            ledger, record,
            operator="iterateInference",
            goal={"goals": [str(goal) for goal in goals if str(goal)],
                  "budget": int(budget)},
            result=report,
            agentId=agentId,
            tenantId=tenantId,
        )
        if row is not None:
            report["ledger"] = {
                "recorded": 1,
                "reportIds": [str(row["report_id"])],
            }
    return report
