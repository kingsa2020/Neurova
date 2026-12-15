# -*- coding: utf-8 -*-
"""O1 CQ 自动正确率：规则可推导子集用独立 oracle 对拍。

CQ-03 的 expected 由 Python 朴素 BFS 从 active 事实算出，actual 取真实
`ForwardChainingEngine.transitiveClosure`（SQL CTE）。两者不一致 → accuracy
下降；没有事实 → `unevidenced`。人工只校准异常项，不逐条填答案。
"""
from __future__ import annotations

import json
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Set

from neurova.core.tenant_scope import tenant_sql_where
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


def _activeFacts(
    store: Any, agentId: str, predicate: str, tenantId: str = "default"
) -> List[Dict[str, Any]]:
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    sql = (
        "SELECT f.fact_id, f.subject_key, f.object_term FROM knowledge_facts f"
        " WHERE f.agent_id = ? AND f.predicate_term_id = ?"
        " AND " + currentClause + " AND f.record_kind = 'triple'"
        " AND " + tenantClause
    )
    return store.queryReadOnly(
        sql, (agentId, predicate, *currentParams, *tenantParams)
    )


def _labelToKey(store: Any, agentId: str, tenantId: str = "default") -> Dict[str, str]:
    rows = store.queryReadOnly(
        "SELECT subject_key, normalized_label FROM knowledge_subjects"
        " WHERE agent_id = ? AND tenant_id = ? AND status = 'active'"
        " AND (merged_into IS NULL OR merged_into = '')",
        (agentId, str(tenantId or "default")),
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
            nextKey = labelToKey.get(obj.strip().lower())
            if nextKey and nextKey == start:
                # 自环不是"可达实体"：引擎 CTE 不把起点算进自己的闭包，
                # oracle 同口径（生产库存在 Skill is_a skill 这类自环行）。
                continue
            reached.add(obj)
            if nextKey:
                stack.extend(graph.get(nextKey, ()))
        closure[start] = reached
    return closure


def _engineClosure(
    engine: Any, agentId: str, predicate: str, tenantId: str = "default"
) -> Dict[str, Set[str]]:
    closure: Dict[str, Set[str]] = defaultdict(set)
    for subjectKey, obj in engine.transitiveClosure(
        agentId, predicate, tenantId=tenantId
    ):
        closure[str(subjectKey)].add(str(obj))
    return closure


def _directRelations(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Dict[str, Set[str]]]:
    """裸 active 事实的直接关系：subject → object → 谓词集合（排除推导行）。"""
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    rows = store.queryReadOnly(
        "SELECT f.subject_key, f.predicate_term_id, f.object_term, f.qualifier_json"
        " FROM knowledge_facts f WHERE f.agent_id = ? AND " + currentClause +
        " AND f.record_kind = 'triple' AND " + tenantClause,
        (agentId, *currentParams, *tenantParams),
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
    store: Any, subjectKeys: Set[str], tenantId: str = "default"
) -> Dict[str, Dict[str, Set[str]]]:
    relations: Dict[str, Dict[str, Set[str]]] = defaultdict(lambda: defaultdict(set))
    tenant = str(tenantId or "default")
    for subjectKey in subjectKeys:
        for row in store.factsForSubject(subjectKey):
            if str(row.get("tenant_id") or "default") != tenant:
                continue
            # factsForSubject 会带叙述记录；CQ-02 问的是三元关系，
            # 与 _directRelations 的 record_kind='triple' 同口径（否则
            # 生产库里 active narrative 行会把正确关系判成不一致）。
            if str(row.get("record_kind") or "triple") != "triple":
                continue
            qualifier = row.get("qualifier") or {}
            if qualifier.get("derived_by"):
                continue
            relations[subjectKey][str(row["object_term"])].add(
                str(row["predicate_term_id"])
            )
    return relations


def _cq02Report(store: Any, agentId: str, tenantId: str = "default") -> Dict[str, Any]:
    expected = _directRelations(store, agentId, tenantId)
    actual = _factsForSubjectRelations(store, set(expected), tenantId)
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


def _relayRules(engine: Any, tenantId: str = "default") -> List[Dict[str, Any]]:
    rules = []
    for rule in engine.rules(tenantId=tenantId) or []:
        body = list(rule.get("body") or [])
        if len(body) != 2:
            continue
        first, second = body
        if str(first.get("subject") or "") != str(
            rule.get("head_subject_var") or "X"
        ):
            continue
        if str(second.get("subject") or "") != str(first.get("object") or ""):
            continue
        rules.append(rule)
    return rules


def _cq05Report(
    store: Any, engine: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """relay 规则体独立推导期望前提，对拍 derivation ledger 的实际前提集。"""
    rules = _relayRules(engine, tenantId=tenantId)
    if not rules:
        return {
            "cqId": "CQ-05", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
        }
    labelToKey = _labelToKey(store, agentId, tenantId)
    cache: Dict[str, List[Dict[str, Any]]] = {}

    def _facts(predicate: str) -> List[Dict[str, Any]]:
        if predicate not in cache:
            cache[predicate] = _activeFacts(store, agentId, predicate, tenantId)
        return cache[predicate]

    rulesByHead: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for rule in rules:
        rulesByHead[str(rule.get("head_predicate") or "")].append(rule)

    cases: List[bool] = []
    for derivedId in store._derivationLedger.derivedFactIds():
        row = store.fact(derivedId)
        if not row or str(row.get("status") or "") != "active":
            continue
        # 多 agent 共库：只对拍本 agent 的派生行，否则 kai 的推导会被
        # default 读面拿去和 default 前提比，恒 0（生产实测 7 条被埋）。
        if str(row.get("agent_id") or "") != str(agentId):
            continue
        subjectKey = str(row.get("subject_key") or "")
        objectTerm = str(row.get("object_term") or "")
        expectedSets = set()
        for rule in rulesByHead.get(str(row.get("predicate_term_id") or ""), []):
            first, second = list(rule.get("body") or [])
            firstPredicate = str(first.get("atom") or first.get("predicate") or "")
            secondPredicate = str(second.get("atom") or second.get("predicate") or "")
            for firstFact in _facts(firstPredicate):
                if str(firstFact["subject_key"]) != subjectKey:
                    continue
                bridge = str(firstFact["object_term"])
                bridgeKey = labelToKey.get(bridge.strip().lower())
                if not bridgeKey:
                    continue
                for secondFact in _facts(secondPredicate):
                    if (
                        str(secondFact["subject_key"]) == bridgeKey
                        and str(secondFact["object_term"]) == objectTerm
                    ):
                        expectedSets.add(
                            frozenset({
                                str(firstFact["fact_id"]),
                                str(secondFact["fact_id"]),
                            })
                        )
        # 账本按前提记边、不按证明分组：同一结论有两条独立证明时，读回的是
        # 两对前提的并集（A→B→D 与 A→C→D 留下 4 条边）。判据因此改为：
        # 每条实际前提都归属某组合法证明，且至少存在一组完整证明；结论自指
        # 的环上边不参与对拍（它不是一条可用的证明前提）。
        expectedSets = {pair for pair in expectedSets if derivedId not in pair}
        if not expectedSets:
            continue
        validPremises = {premise for pair in expectedSets for premise in pair}
        actual = frozenset(
            str(item["premise_fact_id"])
            for item in store._derivationLedger.premisesOf(derivedId)
            if str(item["premise_fact_id"]) != derivedId
        )
        cases.append(bool(actual) and actual <= validPremises
                     and any(pair <= actual for pair in expectedSets))
    if not cases:
        return {
            "cqId": "CQ-05", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
        }
    accuracy = round(sum(1 for exact in cases if exact) / len(cases), 4)
    return {
        "cqId": "CQ-05", "caseCount": len(cases),
        "exactRecall": accuracy, "accuracy": accuracy,
        "accuracyState": "measured",
    }


def _cq10Report(
    store: Any, agentId: str, asOfs: Sequence[str], tenantId: str = "default"
) -> Dict[str, Any]:
    """双时态：裸 valid_from/valid_until 过滤 vs `factsBitemporal` 读面。"""
    rows = store.queryReadOnly(
        "SELECT fact_id, valid_from, valid_until, recorded_at, status"
        " FROM knowledge_facts WHERE agent_id = ? AND tenant_id = ?"
        " AND record_kind = 'triple'",
        (agentId, str(tenantId or "default")),
    )
    windowed = [
        row for row in rows
        if str(row.get("valid_from") or "") or str(row.get("valid_until") or "")
    ]
    if not windowed or not asOfs:
        # 生产事实很少写 valid 窗口，但 recorded_at/retracted_at 是真实事务时间；
        # 用 knownAt 轴仍可测双时态读面（不伪造 valid_from）。
        txnRows = store.queryReadOnly(
            "SELECT fact_id, COALESCE(NULLIF(state_plan_activated_at, ''),"
            " recorded_at) AS txn, retracted_at,"
            " COALESCE(state_plan_status, '') AS plan"
            " FROM knowledge_facts WHERE agent_id = ? AND tenant_id = ?"
            " AND record_kind = 'triple'",
            (agentId, str(tenantId or "default")),
        )
        txnRows = [
            row for row in txnRows
            if str(row.get("plan") or "") in ("", "activated")
            and str(row.get("txn") or "")
        ]
        if not txnRows:
            return {
                "cqId": "CQ-10", "caseCount": 0, "exactRecall": None,
                "accuracy": None, "accuracyState": "unevidenced",
            }
        boundaries = sorted({str(row["txn"]) for row in txnRows})
        selected = sorted({
            boundaries[0],
            boundaries[len(boundaries) // 2],
            boundaries[-1],
        })
        cases: List[bool] = []
        for boundary in selected:
            expected = {
                str(row["fact_id"]) for row in txnRows
                if str(row["txn"]) <= boundary
                and (
                    not str(row.get("retracted_at") or "")
                    or boundary < str(row["retracted_at"])
                )
            }
            actual = {
                str(row["fact_id"])
                for row in store.factsBitemporal(
                    agentId, tenantId=str(tenantId or "default"), knownAt=boundary)
            }
            cases.append(expected == actual)
        accuracy = round(sum(1 for exact in cases if exact) / len(cases), 4)
        return {
            "cqId": "CQ-10", "caseCount": len(cases),
            "exactRecall": accuracy, "accuracy": accuracy,
            "accuracyState": "measured", "accuracyBasis": "knownAt",
        }
    cases: List[bool] = []
    for asOf in asOfs:
        boundary = str(asOf)
        expected = {
            str(row["fact_id"])
            for row in rows
            if str(row.get("status") or "") == "active"
            and (
                not str(row.get("valid_from") or "")
                or str(row.get("valid_from")) <= boundary
            )
            and (
                not str(row.get("valid_until") or "")
                or boundary < str(row.get("valid_until"))
            )
        }
        actual = {
            str(row["fact_id"])
            for row in store.factsBitemporal(agentId, asOf=boundary)
        }
        cases.append(expected == actual)
    accuracy = round(sum(1 for exact in cases if exact) / len(cases), 4)
    return {
        "cqId": "CQ-10", "caseCount": len(cases),
        "exactRecall": accuracy, "accuracy": accuracy,
        "accuracyState": "measured",
    }


def _activeSubjectKeysForObject(
    store: Any, agentId: str, predicate: str, objectConst: str,
    tenantId: str = "default",
) -> Set[str]:
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    rows = store.queryReadOnly(
        "SELECT f.subject_key FROM knowledge_facts f"
        " WHERE f.agent_id = ? AND f.predicate_term_id = ? AND f.object_term = ?"
        " AND " + currentClause + " AND f.record_kind = 'triple'"
        " AND " + tenantClause,
        (agentId, predicate, objectConst, *currentParams, *tenantParams),
    )
    return {str(row["subject_key"]) for row in rows}


def _cq01Report(
    store: Any, engine: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """条件类推导：独立求 body 原子主体交集，对拍实际派生实例。"""
    rules = [
        rule for rule in (engine.rules(tenantId=tenantId) or [])
        if str(rule.get("head_object_const") or "")
    ]
    if not rules:
        return {
            "cqId": "CQ-01", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
        }
    cases: List[bool] = []
    for rule in rules:
        headVar = str(rule.get("head_subject_var") or "X")
        expected: Optional[Set[str]] = None
        valid = True
        for atom in rule.get("body") or []:
            if str(atom.get("subject") or "") != headVar:
                valid = False
                break
            objectConst = str(
                atom.get("objectConst") or atom.get("object_const") or ""
            )
            predicate = str(atom.get("atom") or atom.get("predicate") or "")
            if not objectConst or not predicate:
                valid = False
                break
            subjects = _activeSubjectKeysForObject(
                store, agentId, predicate, objectConst, tenantId
            )
            expected = subjects if expected is None else (expected & subjects)
        if not valid or expected is None:
            continue
        headObject = str(rule.get("head_object_const") or "")
        headPredicate = str(rule.get("head_predicate") or "")
        currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
        tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
        rows = store.queryReadOnly(
            "SELECT f.subject_key, f.qualifier_json FROM knowledge_facts f"
            " WHERE f.agent_id = ? AND f.predicate_term_id = ?"
            " AND f.object_term = ? AND " + currentClause
            + " AND f.record_kind = 'triple' AND " + tenantClause,
            (agentId, headPredicate, headObject, *currentParams, *tenantParams),
        )
        actual = set()
        for row in rows:
            try:
                qualifier = json.loads(row.get("qualifier_json") or "{}") or {}
            except (TypeError, ValueError):
                qualifier = {}
            if str(qualifier.get("derived_by") or "") == str(rule.get("rule_id") or ""):
                actual.add(str(row["subject_key"]))
        if not expected and not actual:
            continue  # 0 == 0 不是证据：规则无命中主体时如实报 unevidenced
        cases.append(expected == actual)
    if not cases:
        return {
            "cqId": "CQ-01", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
        }
    accuracy = round(sum(1 for exact in cases if exact) / len(cases), 4)
    return {
        "cqId": "CQ-01", "caseCount": len(cases),
        "exactRecall": accuracy, "accuracy": accuracy,
        "accuracyState": "measured",
    }


def resolveTransitivePredicate(
    store: Any, *, agentId: str = "default", tenantId: str = "default"
) -> str:
    """选生产里事实最多的传递谓词；无声明回落测试默认 `p`。

    CQ-03 的正确率必须对真实传递关系取数；此前读面固定 `predicate="p"`，
    生产库没有 `p` 事实，导致 CQ-03 恒 unevidenced。
    """
    rows = store.queryReadOnly(
        "SELECT head_predicate, body_json FROM ontology_rules"
        " WHERE tenant_id = ? AND enabled = 1",
        (str(tenantId),),
    )
    candidates = set()
    for row in rows:
        head = str(row.get("head_predicate") or "")
        try:
            body = json.loads(row.get("body_json") or "[]") or []
        except (TypeError, ValueError):
            body = []
        predicates = [
            str((atom or {}).get("predicate") or atom.get("atom") or "")
            for atom in body if isinstance(atom, dict)
        ]
        if head and len(predicates) >= 2 and all(
            predicate == head for predicate in predicates
        ):
            candidates.add(head)
    if not candidates:
        termRows = store.queryReadOnly(
            "SELECT DISTINCT term_id FROM ontology_terms"
            " WHERE tenant_id = ? AND transitive = 1",
            (str(tenantId),),
        )
        candidates = {
            str(row.get("term_id") or "") for row in termRows
            if str(row.get("term_id") or "").strip()
        }
    candidates = sorted(candidates)
    if not candidates:
        return "p"
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    best = ("p", -1)
    for predicate in candidates:
        countRow = store.queryReadOnly(
            "SELECT COUNT(*) AS n FROM knowledge_facts f"
            " WHERE f.agent_id = ? AND f.predicate_term_id = ? AND "
            + currentClause + " AND f.record_kind = 'triple' AND " + tenantClause,
            (str(agentId), predicate, *currentParams, *tenantParams),
        )
        count = int(countRow[0]["n"]) if countRow else 0
        if count > best[1]:
            best = (predicate, count)
    return best[0] if best[1] > 0 else (candidates[0] if len(candidates) == 1 else "p")


def evaluateCqAccuracy(
    store: Any,
    engine: Any,
    *,
    agentId: str = "default",
    tenantId: str = "default",
    predicate: str = "p",
    asOfs: Sequence[str] = (),
) -> List[Dict[str, Any]]:
    """跑规则可推导 CQ 子集，返回逐 CQ 的 accuracy 读数。"""
    expected = _naiveClosure(
        _activeFacts(store, agentId, predicate, tenantId),
        _labelToKey(store, agentId, tenantId),
    )
    actual = _engineClosure(engine, agentId, predicate, tenantId)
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
            _cq02Report(store, agentId, tenantId),
            _cq05Report(store, engine, agentId, tenantId),
            _cq10Report(store, agentId, asOfs, tenantId),
            _cq01Report(store, engine, agentId, tenantId),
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
        _cq02Report(store, agentId, tenantId),
        _cq05Report(store, engine, agentId, tenantId),
        _cq10Report(store, agentId, asOfs, tenantId),
        _cq01Report(store, engine, agentId, tenantId),
    ]
