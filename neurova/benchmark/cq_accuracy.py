# -*- coding: utf-8 -*-
"""O1 CQ 自动正确率：规则可推导子集用独立 oracle 对拍。

CQ-03 的 expected 由 Python 朴素 BFS 从 active 事实算出，actual 取真实
`ForwardChainingEngine.transitiveClosure`（SQL CTE）。两者不一致 → accuracy
下降；没有事实 → `unevidenced`。人工只校准异常项，不逐条填答案。
"""
from __future__ import annotations

import json
from collections import defaultdict
from typing import Any, Dict, List, Sequence, Set

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


def _activeFacts(
    store: Any, agentId: str, predicate: str
) -> List[Dict[str, Any]]:
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    sql = (
        "SELECT f.subject_key, f.object_term FROM knowledge_facts f"
        " WHERE f.agent_id = ? AND f.predicate_term_id = ?"
        " AND " + currentClause + " AND f.record_kind = 'triple'"
    )
    return store.queryReadOnly(
        sql, (agentId, predicate, *currentParams)
    )


def _labelToKey(store: Any, agentId: str) -> Dict[str, str]:
    rows = store.queryReadOnly(
        "SELECT subject_key, normalized_label FROM knowledge_subjects"
        " WHERE agent_id = ? AND status = 'active'"
        " AND (merged_into IS NULL OR merged_into = '')",
        (agentId,),
    )
    return {str(row["normalized_label"]): str(row["subject_key"]) for row in rows}


def _naiveClosure(
    facts: Sequence[Dict[str, Any]], labelToKey: Dict[str, str]
) -> Dict[str, Set[str]]:
    graph: Dict[str, Set[str]] = defaultdict(set)
    for row in facts:
        graph[str(row["subject_key"])].add(str(row["object_term"]))
    closure: Dict[str, Set[str]] = {}
    for start in graph:
        reached: Set[str] = set()
        stack = list(graph[start])
        while stack:
            obj = stack.pop()
            if obj in reached:
                continue
            reached.add(obj)
            nextKey = labelToKey.get(obj.strip().lower())
            if nextKey and nextKey != start:
                stack.extend(graph.get(nextKey, ()))
        closure[start] = reached
    return closure


def _engineClosure(
    engine: Any, agentId: str, predicate: str
) -> Dict[str, Set[str]]:
    closure: Dict[str, Set[str]] = defaultdict(set)
    for subjectKey, obj in engine.transitiveClosure(agentId, predicate):
        closure[str(subjectKey)].add(str(obj))
    return closure


def _directRelations(
    store: Any, agentId: str
) -> Dict[str, Dict[str, Set[str]]]:
    """裸 active 事实的直接关系：subject → object → 谓词集合（排除推导行）。"""
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    rows = store.queryReadOnly(
        "SELECT f.subject_key, f.predicate_term_id, f.object_term, f.qualifier_json"
        " FROM knowledge_facts f WHERE f.agent_id = ? AND " + currentClause +
        " AND f.record_kind = 'triple'",
        (agentId, *currentParams),
    )
    relations: Dict[str, Dict[str, Set[str]]] = defaultdict(lambda: defaultdict(set))
    for row in rows:
        qualifier = json.loads(row.get("qualifier_json") or "{}") or {}
        if qualifier.get("derived_by"):
            continue
        relations[str(row["subject_key"])][str(row["object_term"])].add(
            str(row["predicate_term_id"])
        )
    return relations


def _factsForSubjectRelations(
    store: Any, subjectKeys: Set[str]
) -> Dict[str, Dict[str, Set[str]]]:
    relations: Dict[str, Dict[str, Set[str]]] = defaultdict(lambda: defaultdict(set))
    for subjectKey in subjectKeys:
        for row in store.factsForSubject(subjectKey):
            qualifier = row.get("qualifier") or {}
            if qualifier.get("derived_by"):
                continue
            relations[subjectKey][str(row["object_term"])].add(
                str(row["predicate_term_id"])
            )
    return relations


def _cq02Report(store: Any, agentId: str) -> Dict[str, Any]:
    expected = _directRelations(store, agentId)
    actual = _factsForSubjectRelations(store, set(expected))
    pairs = {
        (subjectKey, obj)
        for subjectKey, objects in expected.items()
        for obj in objects
    } | {
        (subjectKey, obj)
        for subjectKey, objects in actual.items()
        for obj in objects
    }
    if not pairs:
        return {
            "cqId": "CQ-02", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
        }
    exact = sum(
        1 for subjectKey, obj in pairs
        if expected.get(subjectKey, {}).get(obj, set())
        == actual.get(subjectKey, {}).get(obj, set())
    )
    accuracy = round(exact / len(pairs), 4)
    return {
        "cqId": "CQ-02", "caseCount": len(pairs),
        "exactRecall": accuracy, "accuracy": accuracy,
        "accuracyState": "measured",
    }


def evaluateCqAccuracy(
    store: Any,
    engine: Any,
    *,
    agentId: str = "default",
    predicate: str = "p",
) -> List[Dict[str, Any]]:
    """跑规则可推导 CQ 子集，返回逐 CQ 的 accuracy 读数。"""
    expected = _naiveClosure(
        _activeFacts(store, agentId, predicate),
        _labelToKey(store, agentId),
    )
    actual = _engineClosure(engine, agentId, predicate)
    subjects = set(expected) | set(actual)
    if not subjects:
        return [
            {
                "cqId": "CQ-03",
                "caseCount": 0,
                "exactRecall": None,
                "accuracy": None,
                "accuracyState": "unevidenced",
            },
            _cq02Report(store, agentId),
        ]
    exact = sum(
        1 for subjectKey in subjects
        if expected.get(subjectKey, set()) == actual.get(subjectKey, set())
    )
    accuracy = round(exact / len(subjects), 4)
    return [
        {
            "cqId": "CQ-03",
            "caseCount": len(subjects),
            "exactRecall": accuracy,
            "accuracy": accuracy,
            "accuracyState": "measured",
        },
        _cq02Report(store, agentId),
    ]
