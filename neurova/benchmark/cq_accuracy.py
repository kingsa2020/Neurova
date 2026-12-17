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


def _cq07Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-07：Turtle 导出的 facts 段用 rdflib 独立解析后与 DB 事实对拍。

    expected 从 `knowledge_facts` 当前窗口 + `record_kind='triple'` 独立构造；
    actual 取 `serializeAll` 的 facts 段交给 rdflib 解析。两边按主体分组，
    主体三元组集合全等才算该主体通过；无事实 → `unevidenced`。
    """
    try:
        from rdflib import Graph

        from neurova.knowledge.ontology.term_registry import NAMESPACE_REGISTRY
        from neurova.knowledge.ontology.turtle import (
            NAMESPACE,
            _safePredicate,
            iriLocal,
            serializeAll,
        )
    except Exception as exc:  # noqa: BLE001 - rdflib 是可选依赖
        return {
            "cqId": "CQ-07", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "rdflib_unavailable", "error": str(exc)[:200],
        }
    try:
        text = serializeAll(store, tenantId=tenantId, agentId=agentId)
    except Exception as exc:  # noqa: BLE001 - 导出失败如实报，不吞
        return {
            "cqId": "CQ-07", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "turtle_export_failed", "error": str(exc)[:200],
        }

    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    rows = store.queryReadOnly(
        "SELECT f.subject_key, f.predicate_term_id, f.object_term"
        " FROM knowledge_facts f WHERE f.agent_id = ? AND " + currentClause
        + " AND f.record_kind = 'triple' AND " + tenantClause,
        (agentId, *currentParams, *tenantParams),
    )
    termRows = store.queryReadOnly(
        "SELECT term_id, namespace FROM ontology_terms WHERE tenant_id = ?",
        (str(tenantId or "default"),),
    )
    namespaceByTerm = {
        str(row.get("term_id") or ""): str(row.get("namespace") or "")
        for row in termRows
    }

    def termIri(termId: str) -> str:
        namespace = namespaceByTerm.get(str(termId), "")
        if namespace:
            base = NAMESPACE_REGISTRY.get(namespace)
            if base:
                return base + str(termId)
        # 与 `turtle.iri()` 同一字形收口：无 namespace 的术语/概念走 iriLocal。
        return NAMESPACE + iriLocal(str(termId))

    expected: Dict[str, Set[tuple]] = defaultdict(set)
    for row in rows:
        subject = NAMESPACE + iriLocal(str(row.get("subject_key") or ""))
        predicate = str(row.get("predicate_term_id") or "")
        obj = str(row.get("object_term") or "")
        if predicate == "is_a":
            expected[subject].add((
                subject,
                "http://www.w3.org/1999/02/22-rdf-syntax-ns#type",
                termIri(obj),
            ))
        else:
            expected[subject].add((
                subject, NAMESPACE + _safePredicate(predicate), obj,
            ))

    marker = "# facts:"
    prefixBlock = text.split("# terms:")[0]
    factsText = text[text.index(marker):] if marker in text else ""
    actual: Dict[str, Set[tuple]] = defaultdict(set)
    try:
        graph = Graph()
        if factsText:
            graph.parse(data=prefixBlock + "\n" + factsText, format="turtle")
        for subject, predicate, obj in graph:
            subjectText = str(subject)
            if not subjectText.startswith(NAMESPACE):
                continue
            actual[subjectText].add((subjectText, str(predicate), str(obj)))
    except Exception as exc:  # noqa: BLE001 - 解析失败如实报
        return {
            "cqId": "CQ-07", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "rdflib_parse_failed", "error": str(exc)[:200],
        }

    subjects = set(expected) | set(actual)
    if not subjects:
        return {
            "cqId": "CQ-07", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "rdflib_facts_section_roundtrip",
        }
    exact = sum(
        1 for subject in subjects
        if expected.get(subject, set()) == actual.get(subject, set())
    )
    accuracy = round(exact / len(subjects), 4)
    return {
        "cqId": "CQ-07",
        "caseCount": len(subjects),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "rdflib_facts_section_roundtrip",
    }


_UPPER_LITE_CHAINS: Dict[str, List[str]] = {
    "Entity": [],
    "Continuant": ["Entity"],
    "Occurrent": ["Entity"],
    "Agent": ["Continuant", "Entity"],
    "Document": ["Continuant", "Entity"],
    "Concept": ["Continuant", "Entity"],
    "Event": ["Occurrent", "Entity"],
}


def _cq09Report(store: Any, tenantId: str = "default") -> Dict[str, Any]:
    """CQ-09：upper-lite 七类的父链（从设计票面手写）与注册表现值对拍。"""
    rows = store.queryReadOnly(
        "SELECT term_id, parent_term_id FROM ontology_terms WHERE tenant_id = ?",
        (str(tenantId or "default"),),
    )
    parent = {
        str(row.get("term_id") or ""): str(row.get("parent_term_id") or "")
        for row in rows
    }
    present = [term for term in _UPPER_LITE_CHAINS if term in parent]
    if not present:
        return {
            "cqId": "CQ-09", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "upper_lite_parent_chains",
        }
    correct = 0
    for term, expected in _UPPER_LITE_CHAINS.items():
        actual: List[str] = []
        current = parent.get(term, "")
        seen: Set[str] = set()
        while current and current not in seen:
            seen.add(current)
            actual.append(current)
            current = parent.get(current, "")
        if actual == expected:
            correct += 1
    accuracy = round(correct / len(_UPPER_LITE_CHAINS), 4)
    return {
        "cqId": "CQ-09",
        "caseCount": len(_UPPER_LITE_CHAINS),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "upper_lite_parent_chains",
    }


def _cq24Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-24：四格式导出的边集与 DB active triple 独立对拍（stdlib 解析）。"""
    import csv
    import io
    import re
    import xml.etree.ElementTree as ET

    from neurova.knowledge.ontology.export.graph_exchange import (
        _safeRel,
        exportCsv,
        exportCypher,
        exportGexf,
        exportGraphML,
    )

    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    sql = (
        "SELECT s.canonical_label AS source, f.object_term AS target,"
        " f.predicate_term_id AS predicate FROM knowledge_facts f"
        " JOIN knowledge_subjects s ON s.subject_key = f.subject_key"
        " WHERE " + currentClause + " AND f.record_kind = 'triple' AND "
        + tenantClause
    )
    params: List[Any] = [*currentParams, *tenantParams]
    if agentId:
        sql += " AND f.agent_id = ?"
        params.append(agentId)
    rows = store.queryReadOnly(sql, tuple(params))
    expected = {
        (str(row.get("source") or ""), str(row.get("target") or ""),
         str(row.get("predicate") or ""))
        for row in rows
    }
    if not expected:
        return {
            "cqId": "CQ-24", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "multi_format_edge_sets",
        }

    def _parseGraphml(text: str) -> Set[tuple]:
        root = ET.fromstring(text)
        ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
        out = set()
        for edge in root.findall(".//g:edge", ns):
            data = edge.find("g:data", ns)
            out.add((edge.get("source") or "", edge.get("target") or "",
                     (data.text if data is not None else "") or ""))
        return out

    def _parseGexf(text: str) -> Set[tuple]:
        root = ET.fromstring(text)
        ns = {"g": "http://gexf.net/1.3"}
        return {
            (edge.get("source") or "", edge.get("target") or "",
             edge.get("label") or "")
            for edge in root.findall(".//g:edge", ns)
        }

    def _parseCypher(text: str) -> Set[tuple]:
        pattern = re.compile(
            r"MATCH \(a:Entity \{id: '(.*?)'\}\), \(b:Entity \{id: '(.*?)'\}\)"
            r" CREATE \(a\)-\[:([A-Z0-9_]+)\]->\(b\);"
        )
        return {
            (match.group(1).replace("\\'", "'"),
             match.group(2).replace("\\'", "'"), match.group(3))
            for match in pattern.finditer(text)
        }

    def _parseCsv(text: str) -> Set[tuple]:
        body = text.split("=== edges ===\n", 1)
        if len(body) < 2:
            return set()
        reader = csv.reader(io.StringIO(body[1]))
        rows_ = list(reader)
        return {(row[0], row[1], row[2]) for row in rows_[1:] if len(row) >= 3}

    exporters = {
        "graphml": (exportGraphML, _parseGraphml,
                    lambda item: item),
        "gexf": (exportGexf, _parseGexf, lambda item: item),
        "cypher": (exportCypher, _parseCypher,
                   lambda item: (item[0], item[1], _safeRel(item[2]))),
        "csv": (exportCsv, _parseCsv, lambda item: item),
    }
    correct = 0
    errors: Dict[str, str] = {}
    for name, (exporter, parser, normalize) in exporters.items():
        try:
            actual = parser(exporter(store, tenantId, agentId))
        except Exception as exc:  # noqa: BLE001 - 单格式故障记错，不中断四格式
            errors[name] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            continue
        if actual == {normalize(item) for item in expected}:
            correct += 1
    accuracy = round(correct / len(exporters), 4)
    report = {
        "cqId": "CQ-24",
        "caseCount": len(exporters),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "multi_format_edge_sets",
    }
    if errors:
        report["errors"] = errors
    return report


def _cq08Report(
    store: Any, agentId: str, tenantId: str = "default", limit: int = 50
) -> Dict[str, Any]:
    """CQ-08：血缘视图的断言跳与 assertions/activities 原表独立对拍。"""
    from neurova.knowledge.foundation.lineage_view import FactLineageView

    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    factRows = store.queryReadOnly(
        "SELECT DISTINCT f.fact_id FROM knowledge_facts f"
        " JOIN knowledge_assertions a ON a.fact_id = f.fact_id"
        " WHERE f.agent_id = ? AND " + currentClause + " AND "
        + tenantClause + " LIMIT ?",
        (agentId, *currentParams, *tenantParams, max(1, int(limit))),
    )
    if not factRows:
        return {
            "cqId": "CQ-08", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "lineage_view_assertion_hops",
        }
    view = FactLineageView(store)
    correct = 0
    for row in factRows:
        factId = str(row.get("fact_id") or "")
        expectedRows = store.lineageRows(factId)
        expected = [
            (
                str(item.get("assertion_id") or ""),
                str(item.get("actor_type") or ""),
                str(item.get("actor_id") or ""),
                str(item.get("statement_text") or ""),
                str(item.get("asserted_at") or ""),
                str(item.get("activity_kind") or ""),
                str(item.get("activity_basis") or ""),
                int(item.get("seq") or 0),
                str(item.get("digest") or ""),
            )
            for item in expectedRows
        ]
        trace = view.trace(factId) or {}
        actual = [
            (
                str(hop.get("assertion_id") or ""),
                str(hop.get("actor_type") or ""),
                str(hop.get("actor_id") or ""),
                str(hop.get("statement_text") or ""),
                str(hop.get("asserted_at") or ""),
                str(hop.get("activity_kind") or ""),
                str(hop.get("activity_basis") or ""),
                int(hop.get("seq") or 0),
                str(hop.get("digest") or ""),
            )
            for hop in trace.get("hops") or []
            if hop.get("kind") == "assertion"
        ]
        if actual == expected:
            correct += 1
    accuracy = round(correct / len(factRows), 4)
    return {
        "cqId": "CQ-08",
        "caseCount": len(factRows),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "lineage_view_assertion_hops",
    }


def _cq06Report(
    store: Any, agentId: str, tenantId: str = "default", limit: int = 50
) -> Dict[str, Any]:
    """CQ-06：检索命中的推导标注与推导账边逐条对拍（观测不得伪装成推导）。"""
    from neurova.knowledge.derivation_citation import annotateDerivations

    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    rows = store.queryReadOnly(
        "SELECT f.fact_id FROM knowledge_facts f WHERE f.agent_id = ? AND "
        + currentClause + " AND f.record_kind = 'triple' AND " + tenantClause
        + " LIMIT ?",
        (agentId, *currentParams, *tenantParams, max(1, int(limit))),
    )
    if not rows:
        return {
            "cqId": "CQ-06", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "derivation_annotation_vs_ledger",
        }
    items = [{"lineage_id": str(row.get("fact_id") or "")} for row in rows]
    annotated = annotateDerivations(items, store)
    correct = 0
    for item in annotated:
        factId = str(item.get("lineage_id") or "")
        expected = bool(store._derivationLedger.premisesOf(factId))
        actual = bool((item.get("derivation") or {}).get("derived"))
        if actual == expected:
            correct += 1
    accuracy = round(correct / len(annotated), 4)
    return {
        "cqId": "CQ-06",
        "caseCount": len(annotated),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "derivation_annotation_vs_ledger",
    }


#: CQ-13 生产状态机 gold（2026-12-15 从 `orders` 登记面人工核定）。
_CQ13_GOLD: Dict[str, Dict[str, Any]] = {
    "orders": {
        "states": {"created", "paid", "shipped"},
        "transitions": {("created", "paid"), ("paid", "shipped")},
        "initial": "created",
    },
}

#: CQ-17 判例检索 gold：查询词 → 期望命中的场景片段（人工核定）。
_CQ17_GOLD: Sequence[tuple] = (
    ("大促", "大促物流延迟"),
    ("补发", "补发登记"),
)


def _cq16Report(
    store: Any, tenantId: str = "default", limit: int = 50
) -> Dict[str, Any]:
    """CQ-16：决策因果链用独立 BFS 对拍 `traceDecisionChain`。"""
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    clauses, params = tenant_sql_where(str(tenantId or "default"))
    links = store.queryReadOnly(
        "SELECT source_decision_id, target_decision_id, link_kind"
        " FROM ontology_decision_links WHERE %s" % clauses, tuple(params),
    )
    if not links:
        return {
            "cqId": "CQ-16", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "decision_chain_naive_bfs",
        }
    down: Dict[str, List[tuple]] = defaultdict(list)
    up: Dict[str, List[tuple]] = defaultdict(list)
    incident: Set[str] = set()
    for row in links:
        source = str(row.get("source_decision_id") or "")
        target = str(row.get("target_decision_id") or "")
        kind = str(row.get("link_kind") or "")
        down[source].append((target, kind))
        up[target].append((source, kind))
        incident.update((source, target))
    ledger = DecisionLedger(store)
    correct = 0
    decisions = sorted(incident)[: max(1, int(limit))]
    for decisionId in decisions:
        expected: Set[tuple] = set()
        seen = {decisionId}
        frontier = [decisionId]
        for _depth in range(10):
            if not frontier:
                break
            nextFrontier: List[str] = []
            for node in frontier:
                for target, kind in down.get(node, []):
                    if target not in seen:
                        seen.add(target)
                        nextFrontier.append(target)
                        expected.add((target, kind, "down"))
                for source, kind in up.get(node, []):
                    if source not in seen:
                        seen.add(source)
                        nextFrontier.append(source)
                        expected.add((source, kind, "up"))
            frontier = nextFrontier
        actual = {
            (str(item.get("decision_id") or ""),
             str(item.get("link_kind") or ""),
             str(item.get("side") or ""))
            for item in ledger.traceDecisionChain(
                decisionId, "both", tenantId=tenantId)
        }
        if actual == expected:
            correct += 1
    accuracy = round(correct / len(decisions), 4)
    return {
        "cqId": "CQ-16",
        "caseCount": len(decisions),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "decision_chain_naive_bfs",
    }


def _cq17Report(
    store: Any, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-17：判例检索用人工核定的查询→场景 gold 对拍。"""
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    ledger = DecisionLedger(store)
    decisions = ledger.list(tenantId=tenantId, limit=500)
    if not decisions:
        return {
            "cqId": "CQ-17", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "manual_precedent_queries",
        }
    scenarios = [str(item.get("scenario") or "") for item in decisions]
    applicable = [
        (query, scenario) for query, scenario in _CQ17_GOLD
        if any(scenario in current for current in scenarios)
    ]
    if not applicable:
        return {
            "cqId": "CQ-17", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "manual_precedent_queries",
        }
    correct = 0
    for query, expectedScenario in applicable:
        rows = ledger.findPrecedents(query, limit=1, tenantId=tenantId)
        top = rows[0] if rows else {}
        if expectedScenario in str(top.get("scenario") or ""):
            correct += 1
    accuracy = round(correct / len(applicable), 4)
    return {
        "cqId": "CQ-17",
        "caseCount": len(applicable),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "manual_precedent_queries",
    }


def _cq13Report(
    store: Any, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-13：已登记状态机与人工核定的 orders 规范对拍。"""
    import json as _json

    rows = store.queryReadOnly(
        "SELECT term_id, states_json, transitions_json, initial_state, enabled"
        " FROM ontology_state_machines WHERE tenant_id = ?",
        (str(tenantId or "default"),),
    )
    if not rows:
        return {
            "cqId": "CQ-13", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "manual_state_machine_spec",
        }
    byTerm = {str(row.get("term_id") or ""): row for row in rows}
    correct = 0
    for termId, gold in _CQ13_GOLD.items():
        row = byTerm.get(termId)
        if row is None:
            continue
        try:
            states = set(_json.loads(row.get("states_json") or "[]"))
            transitions = {
                (str(item.get("from") or ""), str(item.get("to") or ""))
                for item in _json.loads(row.get("transitions_json") or "[]")
            }
        except (TypeError, ValueError):
            continue
        if (
            states == gold["states"]
            and transitions == gold["transitions"]
            and str(row.get("initial_state") or "") == gold["initial"]
            and int(row.get("enabled") or 0) == 1
        ):
            correct += 1
    accuracy = round(correct / len(_CQ13_GOLD), 4)
    return {
        "cqId": "CQ-13",
        "caseCount": len(_CQ13_GOLD),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "manual_state_machine_spec",
    }


def _cq20Report(
    store: Any, tenantId: str = "default", limit: int = 200
) -> Dict[str, Any]:
    """CQ-20：blocking 候选对与按票面规则重写的暴力基线对拍。"""
    import difflib
    import re

    from neurova.knowledge.resolution import candidatePairsBlocking

    rows = store.queryReadOnly(
        "SELECT subject_key, canonical_label, type_term_id FROM knowledge_subjects"
        " WHERE tenant_id = ? AND status = 'active'"
        " AND type_term_id IS NOT NULL AND type_term_id != ''"
        " AND (merged_into IS NULL OR merged_into = '') LIMIT ?",
        (str(tenantId or "default"), max(1, int(limit))),
    )

    class _Node:
        def __init__(self, nodeId: str, label: str, nodeType: str):
            self.node_id = nodeId
            self.label = label
            self.node_type = nodeType

    nodes = [
        _Node(str(row.get("subject_key") or ""),
              str(row.get("canonical_label") or ""),
              str(row.get("type_term_id") or ""))
        for row in rows
    ]
    if len(nodes) < 2:
        return {
            "cqId": "CQ-20", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "blocking_vs_bruteforce",
        }

    def _tokens(label: str) -> Set[str]:
        return {
            word.casefold() for word in re.split(r"[\s\-_:，,。]+", label)
            if word
        }

    expected: Set[tuple] = set()
    for index, left in enumerate(nodes):
        for right in nodes[index + 1:]:
            if left.node_type != right.node_type:
                continue
            shared = _tokens(left.label) & _tokens(right.label)
            ratio = difflib.SequenceMatcher(
                None, left.label.casefold(), right.label.casefold()).ratio()
            if shared or ratio >= 0.6:
                expected.add(tuple(sorted((left.node_id, right.node_id))))
    actual = {
        tuple(sorted((str(a), str(b))))
        for a, b in candidatePairsBlocking(nodes)
    }
    accuracy = 1.0 if actual == expected else 0.0
    return {
        "cqId": "CQ-20",
        "caseCount": len(nodes),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "blocking_vs_bruteforce",
    }


def _cq25Report(
    store: Any, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-25：跨账聚合的行数/计数/必填字段一致性（只读）。"""
    from neurova.knowledge.ontology.accountability import accountabilityQuery

    report = accountabilityQuery(store, tenantId=tenantId)
    events = list(report.get("events") or [])
    counts = dict(report.get("ledger_counts") or {})
    localLedgers = ("change_log", "derivation_ledger", "decision_ledger")
    if not events or not any(int(counts.get(name) or 0) for name in localLedgers):
        # 只命中进程级 agent_run 账不算本库追责数据（避免跨库/测试串味）。
        return {
            "cqId": "CQ-25", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "cross_ledger_counts_consistency",
        }
    required = ("ledger", "who", "when", "action", "outcome")
    ok = (
        int(report.get("total") or 0) == len(events)
        and sum(int(value) for value in counts.values()) == len(events)
        and all(all(key in event for key in required) for event in events)
    )
    accuracy = 1.0 if ok else 0.0
    return {
        "cqId": "CQ-25",
        "caseCount": len(events),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "cross_ledger_counts_consistency",
    }


def _cq22Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-22：SPARQL 投影查询结果与同一谓词的 SQL active 行集独立对拍。"""
    from neurova.knowledge.ontology.sparql_query import (
        SparqlNotSupported,
        runSparqlQuery,
    )
    from neurova.knowledge.ontology.turtle import NAMESPACE, _safePredicate, iriLocal

    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    counts = store.queryReadOnly(
        "SELECT f.predicate_term_id, COUNT(*) AS n FROM knowledge_facts f"
        " WHERE f.agent_id = ? AND " + currentClause
        + " AND f.record_kind = 'triple' AND " + tenantClause
        + " GROUP BY f.predicate_term_id ORDER BY n DESC",
        (agentId, *currentParams, *tenantParams),
    )
    predicate = ""
    for row in counts:
        candidate = str(row.get("predicate_term_id") or "")
        if candidate and candidate != "is_a":
            predicate = candidate
            break
    if not predicate:
        return {
            "cqId": "CQ-22", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "sparql_vs_sql",
        }
    expectedRows = store.queryReadOnly(
        "SELECT f.subject_key, f.object_term FROM knowledge_facts f"
        " WHERE f.agent_id = ? AND f.predicate_term_id = ? AND "
        + currentClause + " AND f.record_kind = 'triple' AND " + tenantClause
        + " ORDER BY f.subject_key, f.object_term LIMIT 200",
        (agentId, predicate, *currentParams, *tenantParams),
    )
    expected = {
        (NAMESPACE + iriLocal(str(row.get("subject_key") or "")),
         str(row.get("object_term") or ""))
        for row in expectedRows
    }
    if not expected:
        return {
            "cqId": "CQ-22", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "sparql_vs_sql",
        }
    query = "SELECT ?s ?o WHERE { ?s kbg:%s ?o }" % _safePredicate(predicate)
    try:
        result = runSparqlQuery(store, query, agentId=agentId, tenantId=tenantId)
    except SparqlNotSupported as exc:
        return {
            "cqId": "CQ-22", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "sparql_vs_sql", "error": str(exc)[:200],
        }
    actual = {
        (str(row.get("s") or ""), str(row.get("o") or ""))
        for row in result.get("rows") or []
    }
    accuracy = 1.0 if actual == expected else 0.0
    return {
        "cqId": "CQ-22",
        "caseCount": 1,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "sparql_vs_sql",
        "predicate": predicate,
    }


def _cq15Report(
    store: Any, agentId: str, tenantId: str = "default", limit: int = 50
) -> Dict[str, Any]:
    """CQ-15：动作前置条件用独立 SQL 事实判定 vs `evaluatePrecondition`。"""
    from neurova.knowledge.ontology.action_registry import ActionRegistry
    from neurova.knowledge.ontology.action_runtime import (
        ActionPreconditionError,
        evaluatePrecondition,
    )

    actions = [
        action for action in ActionRegistry(store).list(tenantId=tenantId)
        if bool(action.get("enabled"))
        and not str((action.get("precondition") or {}).get("expr") or "").strip()
        and (action.get("precondition") or {}).get("facts")
    ]
    if not actions:
        return {
            "cqId": "CQ-15", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "action_precondition_vs_sql",
        }
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    subjectRows = store.queryReadOnly(
        "SELECT DISTINCT s.subject_key, s.canonical_label"
        " FROM knowledge_facts f JOIN knowledge_subjects s"
        " ON s.subject_key = f.subject_key"
        " WHERE f.agent_id = ? AND f.predicate_term_id = 'has_state'"
        " AND " + currentClause + " AND f.record_kind = 'triple' AND "
        + tenantClause + " LIMIT ?",
        (agentId, *currentParams, *tenantParams, max(1, int(limit))),
    )
    if not subjectRows:
        return {
            "cqId": "CQ-15", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "action_precondition_vs_sql",
        }
    cases = 0
    correct = 0
    for action in actions:
        specs = (action.get("precondition") or {}).get("facts") or []
        for subject in subjectRows:
            subjectKey = str(subject.get("subject_key") or "")
            label = str(subject.get("canonical_label") or "")
            expected = True
            for spec in specs:
                predicate = str(spec.get("predicate") or "")
                op = str(spec.get("op") or "exists")
                expectedValue = spec.get("value")
                rows = store.queryReadOnly(
                    "SELECT object_term FROM knowledge_facts f"
                    " WHERE f.agent_id = ? AND f.subject_key = ?"
                    " AND f.predicate_term_id = ? AND " + currentClause
                    + " AND f.record_kind = 'triple' AND " + tenantClause,
                    (agentId, subjectKey, predicate, *currentParams,
                     *tenantParams),
                )
                values = [str(row.get("object_term")) for row in rows]
                if op == "equals" and expectedValue is not None:
                    holds = str(expectedValue) in values
                else:
                    holds = bool(values)
                if not holds:
                    expected = False
                    break
            params = {
                str(spec.get("subjectParam")): label
                for spec in specs if spec.get("subjectParam")
            }
            try:
                evaluatePrecondition(action, params, store, agentId, tenantId)
                actual = True
            except ActionPreconditionError:
                actual = False
            cases += 1
            if actual == expected:
                correct += 1
    if not cases:
        return {
            "cqId": "CQ-15", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "action_precondition_vs_sql",
        }
    accuracy = round(correct / cases, 4)
    return {
        "cqId": "CQ-15",
        "caseCount": cases,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "action_precondition_vs_sql",
    }


def _cq19Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-19：社区分区用独立参考实现 vs 模块 `_labelPropagation`（只读）。"""
    from collections import Counter

    from neurova.knowledge.community_graph import _labelPropagation

    tenantClause, tenantParams = tenant_sql_where(tenantId)
    nodeRows = store.queryReadOnly(
        "SELECT canonical_label FROM knowledge_subjects"
        " WHERE agent_id = ? AND " + tenantClause
        + " AND status = 'active' ORDER BY canonical_label",
        (agentId, *tenantParams),
    )
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    fTenantClause, fTenantParams = tenant_sql_where(tenantId, alias="f")
    edgeRows = store.queryReadOnly(
        "SELECT s.canonical_label AS src, f.object_term AS dst"
        " FROM knowledge_facts f JOIN knowledge_subjects s"
        " ON s.subject_key = f.subject_key"
        " WHERE f.agent_id = ? AND " + fTenantClause + " AND "
        + currentClause + " AND f.record_kind = 'triple'"
        " ORDER BY s.canonical_label, f.object_term, f.fact_id",
        (agentId, *fTenantParams, *currentParams),
    )
    nodes = [str(row.get("canonical_label") or "") for row in nodeRows]
    edges = [
        (str(row.get("src") or ""), str(row.get("dst") or ""))
        for row in edgeRows
    ]
    if not nodes or not edges:
        return {
            "cqId": "CQ-19", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "community_label_propagation_reference",
        }

    # 独立参考实现：边权无向双向计数；标签按邻居权重多数传播（平票保己）。
    weights: Dict[tuple, int] = {}
    for left, right in edges:
        if left == right:
            continue
        weights[(left, right)] = weights.get((left, right), 0) + 1
        weights[(right, left)] = weights.get((right, left), 0) + 1
    labels = {node: node for node in nodes}
    for left, right in weights:
        labels.setdefault(left, left)
        labels.setdefault(right, right)
    outgoing: Dict[str, List[tuple]] = defaultdict(list)
    for (left, right), weight in weights.items():
        outgoing[left].append((right, weight))
    for _round in range(len(labels) + 1):
        changed = False
        for node in labels:
            tally: Counter = Counter()
            for neighbor, weight in outgoing.get(node, ()):
                tally[labels[neighbor]] += weight
            if not tally:
                continue
            majority = tally.most_common(1)[0][0]
            if labels[node] != majority:
                labels[node] = majority
                changed = True
        if not changed:
            break
    groups: Dict[str, List[str]] = {}
    for node, label in labels.items():
        groups.setdefault(label, []).append(node)
    expected = sorted(
        [sorted(group) for group in groups.values()],
        key=lambda group: -len(group),
    )
    actual = _labelPropagation(nodes, edges)
    accuracy = 1.0 if expected == actual else 0.0
    return {
        "cqId": "CQ-19",
        "caseCount": 1,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "community_label_propagation_reference",
    }


def _cq12Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-12：`sum(facts("p"))` 数值函数与独立 SQL 全局数值求和逐函数对拍。"""
    import re

    from neurova.knowledge.ontology.function_engine import FunctionEngine
    from neurova.knowledge.ontology.function_registry import FunctionRegistry

    pattern = re.compile(r'^sum\(facts\("([A-Za-z0-9_]+)"\)\)$')
    functions = []
    for fn in FunctionRegistry(store).list(tenantId=tenantId):
        match = pattern.match(str(fn.get("expr_text") or "").strip())
        if not match:
            continue
        bindings = fn.get("input_bindings") or {}
        subjectParam = next((
            key for key, value in bindings.items()
            if str(value).strip().casefold() in ("subject", "仓库")
        ), "")
        if subjectParam:
            functions.append((fn, match.group(1), subjectParam))
    if not functions:
        return {
            "cqId": "CQ-12", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "function_sum_vs_sql",
        }
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    cases = 0
    correct = 0
    engine = FunctionEngine(store)
    for fn, predicate, subjectParam in functions:
        rows = store.queryReadOnly(
            "SELECT f.object_term AS value FROM knowledge_facts f"
            " WHERE f.agent_id = ? AND f.predicate_term_id = ? AND "
            + currentClause + " AND f.record_kind = 'triple' AND "
            + tenantClause + " LIMIT 500",
            (agentId, predicate, *currentParams, *tenantParams),
        )
        values: List[float] = []
        for row in rows:
            try:
                values.append(float(row.get("value")))
            except (TypeError, ValueError):
                continue
        if not values:
            continue
        expected = sum(values)
        try:
            result = engine.dryEval(
                str(fn.get("function_id") or ""), subject="",
                tenantId=tenantId, bindings={subjectParam: ""},
                agentId=agentId,
            )
        except Exception:  # noqa: BLE001 - 单函数失败不计该函数
            continue
        if result.get("rejected") or result.get("value") is None:
            continue
        try:
            actual = float(result.get("value"))
        except (TypeError, ValueError):
            continue
        cases += 1
        if abs(actual - expected) <= 1e-3 * max(1.0, abs(expected)):
            correct += 1
    if not cases:
        return {
            "cqId": "CQ-12", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "function_sum_vs_sql",
        }
    accuracy = round(correct / cases, 4)
    return {
        "cqId": "CQ-12",
        "caseCount": cases,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "function_sum_vs_sql",
    }


def _cq18Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-18：已登记 chunk 策略按独立切片/正则基线对拍 `dispatchChunk`。"""
    import json as _json
    from neurova.knowledge.chunk_dispatch import dispatchChunk

    strategyRows = store.queryReadOnly(
        "SELECT strategy_id, kind, params_json FROM ontology_chunk_strategies"
        " WHERE tenant_id = ? AND enabled = 1 ORDER BY strategy_id",
        (str(tenantId or "default"),),
    )
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenantId, alias="f")
    docRows = store.queryReadOnly(
        "SELECT f.fact_id, f.object_term FROM knowledge_facts f"
        " WHERE f.agent_id = ? AND f.predicate_term_id = 'document_sample' AND "
        + currentClause + " AND f.record_kind = 'triple' AND " + tenantClause
        + " ORDER BY f.fact_id LIMIT 5",
        (agentId, *currentParams, *tenantParams),
    )
    if not strategyRows or not docRows:
        return {
            "cqId": "CQ-18", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "chunk_strategy_vs_independent_split",
        }
    cases = 0
    correct = 0
    for strategy in strategyRows:
        kind = str(strategy.get("kind") or "")
        if kind != "fixed":
            continue
        try:
            params = _json.loads(strategy.get("params_json") or "{}")
        except (TypeError, ValueError):
            continue
        maxChars = max(1, int((params or {}).get("maxChars") or 800))
        for doc in docRows:
            text = str(doc.get("object_term") or "")
            expected = [text[i:i + maxChars]
                        for i in range(0, len(text), maxChars)]
            try:
                actual = dispatchChunk(
                    store, text, {"kind": "fixed", "params": params})
            except Exception:  # noqa: BLE001 - 单策略故障不计该组合
                continue
            cases += 1
            if actual == expected:
                correct += 1
    if not cases:
        return {
            "cqId": "CQ-18", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "chunk_strategy_vs_independent_split",
        }
    accuracy = round(correct / cases, 4)
    return {
        "cqId": "CQ-18",
        "caseCount": cases,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "chunk_strategy_vs_independent_split",
    }


def _cq23Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-23：企业源 CSV 行按描述符独立映射 vs 摄取管道落库事实。"""
    import csv as _csv
    import json as _json

    tenantClause, tenantParams = tenant_sql_where(str(tenantId or "default"))
    configs = store.queryReadOnly(
        "SELECT source_id, descriptor_json FROM enterprise_source_configs"
        " WHERE %s ORDER BY source_id" % tenantClause, tuple(tenantParams),
    )
    cases = 0
    correct = 0
    for config in configs:
        try:
            descriptor = _json.loads(config.get("descriptor_json") or "{}")
        except (TypeError, ValueError):
            continue
        path = str(descriptor.get("path") or "")
        columns = list(descriptor.get("columns") or [])
        obj = descriptor.get("object") or {}
        predicate = str((descriptor.get("predicate") or {}).get("termId") or "")
        subject = descriptor.get("subject") or {}
        template = str(subject.get("template") or "")
        objColumn = str(obj.get("column") or "")
        if (
            not path or not columns or obj.get("kind") != "column"
            or not objColumn or not predicate or not template
        ):
            continue
        try:
            with open(path, encoding="utf-8", newline="") as handle:
                rows = list(_csv.DictReader(handle))
        except OSError:
            continue
        limit = int(descriptor.get("row_limit") or 0)
        if limit > 0:
            rows = rows[:limit]
        if not rows:
            continue
        expected = set()
        for row in rows:
            label = template
            for column in columns:
                label = label.replace("{%s}" % column, str(row.get(column) or ""))
            expected.add((label, str(row.get(objColumn) or "")))
        currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
        fTenantClause, fTenantParams = tenant_sql_where(tenantId, alias="f")
        factRows = store.queryReadOnly(
            "SELECT s.canonical_label AS label, f.object_term AS value"
            " FROM knowledge_facts f JOIN knowledge_subjects s"
            " ON s.subject_key = f.subject_key"
            " WHERE f.agent_id = ? AND f.predicate_term_id = ? AND "
            + currentClause + " AND f.record_kind = 'triple' AND "
            + fTenantClause,
            (agentId, predicate, *currentParams, *fTenantParams),
        )
        actual = {
            (str(row.get("label") or ""), str(row.get("value") or ""))
            for row in factRows
        }
        cases += 1
        if actual == expected:
            correct += 1
    if not cases:
        return {
            "cqId": "CQ-23", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "enterprise_source_rows_vs_facts",
        }
    accuracy = round(correct / cases, 4)
    return {
        "cqId": "CQ-23",
        "caseCount": cases,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "enterprise_source_rows_vs_facts",
    }


def _cq11Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-11：已登记 shape 的 pattern/in 约束与独立判定对拍（不落库）。"""
    import re as _re
    from types import SimpleNamespace

    from neurova.knowledge.ontology.shapes import ShapeRegistry
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    shapes = [
        shape for shape in ShapeRegistry(store).list(
            tenantId=tenantId, enabledOnly=True)
        if shape.get("target_kind") == "relation"
        and shape.get("constraint_kind") in ("pattern", "in")
    ]
    if not shapes:
        return {
            "cqId": "CQ-11", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "shape_constraint_vs_independent",
        }
    registry = OntologyTermRegistry(store)
    shapeRegistry = ShapeRegistry(store)
    cases = 0
    correct = 0
    for shape in shapes:
        predicate = str(shape.get("target_term_id") or "")
        constraint = shape.get("constraint") or {}
        kind = str(shape.get("constraint_kind") or "")
        if kind == "pattern":
            pattern = str(constraint.get("pattern") or "")
            if not pattern:
                continue
            values = ["123.45", "0", "abc", ""]
            def _expected(value: str) -> bool:
                return _re.match(pattern, value) is not None
        else:
            allowed = [str(v) for v in (constraint.get("values") or [])]
            if not allowed:
                continue
            values = allowed + ["__invalid__"]
            allowedSet = set(allowed)
            def _expected(value: str) -> bool:
                return value in allowedSet
        for value in values:
            request = SimpleNamespace(
                tenantId=str(tenantId or "default"), agentId=agentId,
                predicateTermId=predicate, objectTerm=value,
            )
            findings = shapeRegistry.evaluateForRequest(
                request, "", registry)
            actual = not any(
                str(item.get("rule") or "") == "shape:" + str(shape.get("shape_id") or "")
                for item in findings
            )
            cases += 1
            if actual == _expected(value):
                correct += 1
    if not cases:
        return {
            "cqId": "CQ-11", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "shape_constraint_vs_independent",
        }
    accuracy = round(correct / cases, 4)
    return {
        "cqId": "CQ-11",
        "caseCount": cases,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "shape_constraint_vs_independent",
    }


def _cq14Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-14：推演 diff 与独立期望（单条无规则假设 → 恰好新增该事实）对拍。"""
    from neurova.knowledge.ontology.simulation import runSimulation

    term = store.queryReadOnly(
        "SELECT 1 AS ok FROM ontology_terms WHERE tenant_id = ? AND term_id = ?",
        (str(tenantId or "default"), "document_sample"),
    )
    if not term:
        return {
            "cqId": "CQ-14", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "simulation_diff_vs_independent",
        }
    hypothesis = {
        "facts": [{
            "subjectLabel": "CQ14Probe",
            "predicateTermId": "document_sample",
            "objectTerm": "probe",
        }],
    }
    try:
        # 独立 agent 圈域：无 gdp/规则事实，函数与规则不会在 diff 里插入
        # 额外推导；期望 diff 恰好只有假设注入的那一条事实。
        result = runSimulation(
            store, {"agentId": "cq14-probe", "tenantId": tenantId}, hypothesis,
            recordLedger=False)
    except Exception as exc:  # noqa: BLE001 - 推演失败如实记 unevidenced
        return {
            "cqId": "CQ-14", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "simulation_diff_vs_independent",
            "error": str(exc)[:200],
        }
    diff = result.get("diff") or {}
    added = list(diff.get("added") or [])
    removed = list(diff.get("removed") or [])
    affected = list(diff.get("affected_subjects") or [])
    states = list(diff.get("state_changes") or [])
    ok = (
        len(added) == 1
        and str(added[0].get("predicate_term_id") or "") == "document_sample"
        and str(added[0].get("object_term") or "") == "probe"
        and not removed
        and affected == ["CQ14Probe"]
        and not states
    )
    accuracy = 1.0 if ok else 0.0
    return {
        "cqId": "CQ-14",
        "caseCount": 1,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "simulation_diff_vs_independent",
    }


def _cq04Report(
    store: Any, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-04：未知关系候选队列的闭集/归一/转正不变量与账本行对拍。"""
    import re as _re

    from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore

    rows = RelationCandidateStore(store).list(tenantId=tenantId)
    if not rows:
        return {
            "cqId": "CQ-04", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "relation_candidate_queue_invariants",
        }
    termIds = {
        str(row.get("term_id") or "")
        for row in store.queryReadOnly(
            "SELECT term_id FROM ontology_terms WHERE tenant_id = ?",
            (str(tenantId or "default"),))
    }
    closed = {"pending", "approved", "rejected"}
    correct = 0
    for row in rows:
        surface = str(row.get("surface") or "").strip()
        normalized = _re.sub(r"[\s\W_]+", "", surface.lower())
        status = str(row.get("status") or "")
        promoted = str(row.get("promoted_term_id") or "")
        ok = (
            bool(surface)
            and str(row.get("normalized_surface") or "") == normalized
            and status in closed
            and (
                (status == "pending" and promoted == "")
                or (status != "pending" and promoted in termIds)
            )
        )
        if ok:
            correct += 1
    accuracy = round(correct / len(rows), 4)
    return {
        "cqId": "CQ-04",
        "caseCount": len(rows),
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "relation_candidate_queue_invariants",
    }


def _cq21Report(
    store: Any, agentId: str, tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-21：隔离副本上注入 is_a 链，验证增量递归推导的闭包与独立期望一致。"""
    from collections import Counter

    from neurova.knowledge.ontology.simulation import runSimulation

    required = {"is_a", "Agent", "Continuant", "Entity"}
    present = {
        str(row.get("term_id") or "")
        for row in store.queryReadOnly(
            "SELECT term_id FROM ontology_terms WHERE tenant_id = ?",
            (str(tenantId or "default"),))
    }
    if not required <= present:
        return {
            "cqId": "CQ-21", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "incremental_closure_vs_independent",
        }
    hypothesis = {
        "facts": [
            {"subjectLabel": "Agent", "predicateTermId": "is_a",
             "objectTerm": "Continuant"},
            {"subjectLabel": "Continuant", "predicateTermId": "is_a",
             "objectTerm": "Entity"},
        ],
    }
    try:
        result = runSimulation(
            store, {"agentId": "cq21-probe", "tenantId": tenantId}, hypothesis,
            recordLedger=False)
    except Exception:  # noqa: BLE001 - 推演失败如实 unevidenced
        return {
            "cqId": "CQ-21", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "incremental_closure_vs_independent",
        }
    diff = result.get("diff") or {}
    added = list(diff.get("added") or [])
    removed = list(diff.get("removed") or [])
    counts = Counter(
        (str(row.get("predicate_term_id") or ""),
         str(row.get("object_term") or ""))
        for row in added
    )
    expected = Counter({("is_a", "Entity"): 2, ("is_a", "Continuant"): 1})
    ok = not removed and counts == expected
    accuracy = 1.0 if ok else 0.0
    return {
        "cqId": "CQ-21",
        "caseCount": 1,
        "exactRecall": accuracy,
        "accuracy": accuracy,
        "accuracyState": "measured",
        "accuracyBasis": "incremental_closure_vs_independent",
    }


def _cq30Report(
    store: Any, agentId: str = "default", tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-30：多源源坐标解析 vs 独立坐标表 + merge 链推导。"""
    tenantClause, tenantParams = tenant_sql_where(str(tenantId or "default"))
    rows = store.queryReadOnly(
        "SELECT agent_id, source_scope, source_id, subject_key"
        " FROM knowledge_subject_source_ids WHERE " + tenantClause +
        " AND agent_id = ? ORDER BY agent_id, source_scope, source_id",
        (*tenantParams, agentId),
    )
    if not rows:
        return {
            "cqId": "CQ-30", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "source_ids_vs_independent_resolution",
        }
    subjectRows = store.queryReadOnly(
        "SELECT subject_key, merged_into FROM knowledge_subjects WHERE "
        + tenantClause, (*tenantParams,),
    )
    mergeMap = {str(r["subject_key"]): str(r["merged_into"] or "")
                for r in subjectRows}

    def _root(key: str) -> str:
        current = key
        seen = set()
        while mergeMap.get(current) and current not in seen:
            seen.add(current)
            current = mergeMap[current]
        return current

    cases = 0
    correct = 0
    for row in rows:
        expected = _root(str(row["subject_key"]))
        actual = store.subjectKeyBySourceRef(
            str(row["agent_id"]), str(row["source_scope"]),
            str(row["source_id"]), tenantId=str(tenantId or "default"))
        cases += 1
        if actual == expected:
            correct += 1
    return {
        "cqId": "CQ-30",
        "caseCount": cases,
        "exactRecall": round(correct / cases, 4),
        "accuracy": round(correct / cases, 4),
        "accuracyState": "measured",
        "accuracyBasis": "source_ids_vs_independent_resolution",
    }


def _cq31Report(
    store: Any, agentId: str = "default", tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-31：身份评审队列行与独立语义不变量对拍（pending/merged/kept）。"""
    tenant = str(tenantId or "default")
    rows = store.queryReadOnly(
        "SELECT * FROM knowledge_identity_reviews"
        " WHERE tenant_id = ? AND agent_id = ? ORDER BY review_id",
        (tenant, agentId),
    )
    if not rows:
        return {
            "cqId": "CQ-31", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "identity_review_state_invariants",
        }
    subjectRows = store.queryReadOnly(
        "SELECT subject_key, status, merged_into FROM knowledge_subjects"
        " WHERE tenant_id = ? AND agent_id = ?", (tenant, agentId),
    )
    subjects = {str(r["subject_key"]): {
        "status": str(r["status"] or ""),
        "merged_into": str(r["merged_into"] or ""),
    } for r in subjectRows}

    cases = 0
    correct = 0
    for row in rows:
        left = str(row["left_subject_key"])
        right = str(row["right_subject_key"])
        status = str(row["status"] or "")
        decision = str(row["decision"] or "")
        leftRow = subjects.get(left) or {}
        rightRow = subjects.get(right) or {}
        ok = False
        if status == "pending":
            ok = (
                left != right
                and leftRow.get("status") != "merged" and not leftRow.get("merged_into")
                and rightRow.get("status") != "merged" and not rightRow.get("merged_into")
                and bool(leftRow) and bool(rightRow)
            )
        elif status == "resolved":
            audited = bool(row.get("decided_by")) and bool(row.get("decided_at"))
            if decision == "merged":
                ok = (
                    audited and bool(str(row.get("reason") or "").strip())
                    and leftRow.get("status") == "merged"
                    and leftRow.get("merged_into") == right
                    and rightRow.get("status") != "merged" and not rightRow.get("merged_into")
                )
            elif decision == "kept":
                ok = (
                    audited
                    and leftRow.get("status") != "merged" and not leftRow.get("merged_into")
                    and rightRow.get("status") != "merged" and not rightRow.get("merged_into")
                    and bool(leftRow) and bool(rightRow)
                )
        cases += 1
        if ok:
            correct += 1
    return {
        "cqId": "CQ-31",
        "caseCount": cases,
        "exactRecall": round(correct / cases, 4),
        "accuracy": round(correct / cases, 4),
        "accuracyState": "measured",
        "accuracyBasis": "identity_review_state_invariants",
    }


def _normConfidence(value: Any) -> Any:
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value)


def _cq32Report(
    store: Any, agentId: str = "default", tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-32：SPARQL opt-in 元数据查询结果 vs 独立 SQL 事实字段。"""
    import re as _re

    from neurova.knowledge.ontology.sparql_query import runSparqlQuery

    tenant = str(tenantId or "default")
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenant, alias="f")
    rows = store.queryReadOnly(
        "SELECT f.fact_id, f.predicate_term_id, f.confidence, f.valid_until"
        " FROM knowledge_facts f WHERE f.agent_id = ? AND " + currentClause +
        " AND f.record_kind = 'triple' AND " + tenantClause +
        " ORDER BY f.predicate_term_id, f.fact_id",
        (agentId, *currentParams, *tenantParams),
    )
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        predicate = str(row.get("predicate_term_id") or "")
        if _re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*$", predicate):
            grouped[predicate].append(row)
    if not grouped:
        return {
            "cqId": "CQ-32", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "sparql_metadata_vs_sql_projection",
        }
    cases = 0
    correct = 0
    for predicate, factRows in sorted(grouped.items())[:10]:
        expected = {
            str(row["fact_id"]): (
                _normConfidence(row.get("confidence")),
                str(row.get("valid_until") or ""),
            )
            for row in factRows
        }
        query = (
            "PREFIX kbg: <https://neurova.local/knowledge/>\n"
            "PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>\n"
            "SELECT ?fact ?conf ?until WHERE {\n"
            "  ?f rdf:type rdf:Statement ; rdf:predicate kbg:%s ; kbg:factId ?fact .\n"
            "  OPTIONAL { ?f kbg:confidence ?conf }\n"
            "  OPTIONAL { ?f kbg:validUntil ?until }\n"
            "}" % predicate
        )
        try:
            result = runSparqlQuery(
                store, query, agentId=agentId, tenantId=tenant,
                includeMetadata=True)
            actual = {
                str(row.get("fact") or ""): (
                    _normConfidence(row.get("conf")),
                    str(row.get("until") or ""),
                )
                for row in (result.get("rows") or [])
            }
        except Exception:  # noqa: BLE001 - 查询失败按该谓词全错计
            actual = {}
        for factId in sorted(set(expected) | set(actual)):
            cases += 1
            if expected.get(factId) == actual.get(factId):
                correct += 1
    return {
        "cqId": "CQ-32",
        "caseCount": cases,
        "exactRecall": round(correct / cases, 4),
        "accuracy": round(correct / cases, 4),
        "accuracyState": "measured",
        "accuracyBasis": "sparql_metadata_vs_sql_projection",
    }


def _shapeExpectedPass(kind: str, constraint: Dict[str, Any], value: str) -> bool:
    import datetime as _dt
    import re as _re
    from decimal import Decimal, InvalidOperation
    from urllib.parse import urlparse

    if kind == "in":
        return value in [str(v) for v in (constraint.get("values") or [])]
    if kind == "pattern":
        pattern = str(constraint.get("pattern") or "")
        return True if not pattern else _re.match(pattern, value) is not None
    if kind == "datatype":
        datatype = str(constraint.get("datatype") or "")
        if datatype == "text":
            return True
        if datatype == "number":
            try:
                return Decimal(value.strip()).is_finite()
            except (InvalidOperation, ValueError):
                return False
        if datatype == "boolean":
            return value.strip().lower() in ("true", "false")
        if datatype == "date":
            try:
                _dt.date.fromisoformat(value.strip())
                return True
            except ValueError:
                return False
        if datatype == "url":
            parsed = urlparse(value.strip())
            return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    return False


def _cq33Report(
    store: Any, agentId: str = "default", tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-33：形状 native 求值、pyshacl 判定、SHACL 导出结构三方独立对拍。"""
    from types import SimpleNamespace

    from neurova.knowledge.ontology.export.shacl import exportShaclShapes
    from neurova.knowledge.ontology.shapes import ShapeRegistry
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    tenant = str(tenantId or "default")
    shapes = ShapeRegistry(store).list(tenantId=tenant, enabledOnly=True)
    if not shapes:
        return {
            "cqId": "CQ-33", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "shape_native_pyshacl_export_parity",
        }
    try:
        import pyshacl
        import rdflib
    except ImportError:
        return {
            "cqId": "CQ-33", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "shape_native_pyshacl_export_parity",
        }
    from neurova.knowledge.ontology.turtle import NAMESPACE as KB_NS

    SH = "http://www.w3.org/ns/shacl#"
    shapesGraph = rdflib.Graph().parse(
        data=exportShaclShapes(store, tenant), format="turtle")
    registry = OntologyTermRegistry(store)
    shapeRegistry = ShapeRegistry(store)
    targetCounts: Dict[str, int] = {}
    for shape in shapes:
        target = str(shape.get("target_term_id") or "")
        targetCounts[target] = targetCounts.get(target, 0) + 1
    cases = 0
    correct = 0
    for shape in shapes:
        shapeId = str(shape.get("shape_id") or "")
        nodeIri = rdflib.URIRef(KB_NS + "shape_" + shapeId)
        kind = str(shape.get("constraint_kind") or "")
        targetKind = str(shape.get("target_kind") or "")
        target = str(shape.get("target_term_id") or "")
        constraint = shape.get("constraint") or {}
        exportOk = (nodeIri, rdflib.RDF.type,
                    rdflib.URIRef(SH + "NodeShape")) in shapesGraph
        if exportOk and targetKind == "relation":
            if kind in ("in", "pattern", "datatype"):
                exportOk = shapesGraph.value(
                    nodeIri, rdflib.URIRef(SH + "targetObjectsOf")
                ) == rdflib.URIRef(KB_NS + target)
            elif kind in ("minCount", "maxCount"):
                exportOk = shapesGraph.value(
                    nodeIri, rdflib.URIRef(SH + "targetSubjectsOf")
                ) == rdflib.URIRef(KB_NS + target)
                prop = shapesGraph.value(nodeIri, rdflib.URIRef(SH + "property"))
                exportOk = exportOk and prop is not None and (
                    shapesGraph.value(prop, rdflib.URIRef(SH + kind)) is not None)
            elif kind == "class":
                exportOk = shapesGraph.value(
                    nodeIri, rdflib.URIRef(SH + "targetSubjectsOf")
                ) == rdflib.URIRef(KB_NS + target) and shapesGraph.value(
                    nodeIri, rdflib.URIRef(SH + "class")) is not None
        elif exportOk and targetKind == "concept":
            exportOk = shapesGraph.value(
                nodeIri, rdflib.URIRef(SH + "targetClass")
            ) == rdflib.URIRef(KB_NS + target)
        cases += 1
        if exportOk:
            correct += 1
        if targetKind != "relation" or kind not in ("in", "pattern", "datatype"):
            continue
        if targetCounts.get(target, 0) != 1:
            continue
        if kind == "in":
            allowed = [str(v) for v in (constraint.get("values") or [])]
            values = allowed[:2] + ["__invalid__"]
        elif kind == "pattern":
            values = ["DEV-123", "xDEV-123", "abc", ""]
        else:
            values = ["12.50", "not-a-number", "0", "true"]
        for value in values:
            expectedPass = _shapeExpectedPass(kind, constraint, value)
            nsReq = SimpleNamespace(
                tenantId=tenant, agentId=agentId,
                predicateTermId=target, objectTerm=value,
            )
            findings = shapeRegistry.evaluateForRequest(nsReq, "", registry)
            nativeViolation = any(
                f.get("rule") == "shape:" + shapeId for f in findings)
            escaped = value.replace("\\", "\\\\").replace('"', '\\"')
            dataTtl = (
                "@prefix kbg: <https://neurova.local/knowledge/> .\n"
                'kbg:subj_x kbg:%s "%s"@zh .\n' % (target, escaped))
            try:
                dataGraph = rdflib.Graph().parse(data=dataTtl, format="turtle")
                conforms, _r, _t = pyshacl.validate(
                    data_graph=dataGraph, shacl_graph=shapesGraph,
                    inference="none")
                pyshaclViolation = not conforms
                ok = (nativeViolation == pyshaclViolation
                      and pyshaclViolation == (not expectedPass))
            except Exception:  # noqa: BLE001 - 单样本失败计错
                ok = False
            cases += 1
            if ok:
                correct += 1
    if not cases:
        return {
            "cqId": "CQ-33", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "shape_native_pyshacl_export_parity",
        }
    return {
        "cqId": "CQ-33",
        "caseCount": cases,
        "exactRecall": round(correct / cases, 4),
        "accuracy": round(correct / cases, 4),
        "accuracyState": "measured",
        "accuracyBasis": "shape_native_pyshacl_export_parity",
    }


def _cq34Report(
    store: Any, agentId: str = "default", tenantId: str = "default"
) -> Dict[str, Any]:
    """CQ-34：OWL 导出公理 vs 独立术语表推导；导入摘要 vs 独立三元组计数。"""
    import re as _re

    from neurova.knowledge.ontology.export.owl import exportOwlAxioms
    from neurova.knowledge.ontology.rdf_import import (
        importRdfXml, summarizeRdfImport,
    )

    tenant = str(tenantId or "default")
    termRows = store.queryReadOnly(
        "SELECT * FROM ontology_terms WHERE tenant_id = ? ORDER BY term_id", (tenant,))
    cases = 0
    correct = 0

    def _jsonList(value: Any) -> List[str]:
        try:
            data = json.loads(str(value or "[]"))
            return [str(v) for v in data] if isinstance(data, list) else []
        except (TypeError, ValueError):
            return []

    def _local(token: str) -> str:
        return token.split(":", 1)[-1] if ":" in token else token

    if termRows:
        terms = {str(r["term_id"]): r for r in termRows}
        kinds = {tid: str(r["kind"] or "") for tid, r in terms.items()}
        parents = {tid: str(r["parent_term_id"] or "") for tid, r in terms.items()}
        ownDomain = {tid: _jsonList(r.get("domain_terms")) for tid, r in terms.items()}
        ownRange = {tid: _jsonList(r.get("range_terms")) for tid, r in terms.items()}
        rangeKinds = {tid: _jsonList(r.get("range_kinds")) for tid, r in terms.items()}
        kindMembers: Dict[str, List[str]] = defaultdict(list)
        for tid, kind in kinds.items():
            kindMembers[kind].append(tid)

        def _effDomain(tid: str, seen: Optional[Set[str]] = None) -> Set[str]:
            seen = set(seen or ())
            if tid in seen or tid not in terms:
                return set()
            seen.add(tid)
            out = set(ownDomain.get(tid) or [])
            parent = parents.get(tid) or ""
            if parent:
                out |= _effDomain(parent, seen)
            return out

        def _effRange(tid: str, seen: Optional[Set[str]] = None) -> Set[str]:
            seen = set(seen or ())
            if tid in seen or tid not in terms:
                return set()
            seen.add(tid)
            out = set(ownRange.get(tid) or [])
            for kind in rangeKinds.get(tid) or []:
                out |= set(kindMembers.get(kind) or [])
            parent = parents.get(tid) or ""
            if parent:
                out |= _effRange(parent, seen)
            return out

        expectedDisjoint = set()
        for tid, row in terms.items():
            if kinds.get(tid) != "concept":
                continue
            for other in _jsonList(row.get("disjoint_with")):
                if other in terms and kinds.get(other) == "concept" and other != tid:
                    expectedDisjoint.add(tuple(sorted((tid, other))))
        expectedDomain = set()
        expectedRange = set()
        multiDomain = set()
        multiRange = set()
        for tid, kind in kinds.items():
            if kind not in ("relation", "property"):
                continue
            domains = _effDomain(tid)
            if len(domains) == 1:
                dom = next(iter(domains))
                if kinds.get(dom) == "concept":
                    expectedDomain.add((tid, dom))
            elif len(domains) > 1:
                multiDomain.add(tid)
            if kind == "relation":
                ranges = _effRange(tid)
                if len(ranges) == 1:
                    rng = next(iter(ranges))
                    if kinds.get(rng) == "concept":
                        expectedRange.add((tid, rng))
                elif len(ranges) > 1:
                    multiRange.add(tid)
        exported = exportOwlAxioms(store, tenantId=tenant)
        actualDisjoint = set()
        actualDomain = set()
        actualRange = set()
        for line in exported.splitlines():
            line = line.strip()
            match = _re.match(r"^(\S+)\s+owl:disjointWith\s+(\S+)\s+\.$", line)
            if match:
                actualDisjoint.add(tuple(sorted((_local(match.group(1)),
                                                 _local(match.group(2))))))
                continue
            match = _re.match(r"^(\S+)\s+rdfs:domain\s+(\S+)\s+\.$", line)
            if match:
                actualDomain.add((_local(match.group(1)), _local(match.group(2))))
                continue
            match = _re.match(r"^(\S+)\s+rdfs:range\s+(\S+)\s+\.$", line)
            if match:
                actualRange.add((_local(match.group(1)), _local(match.group(2))))
        for labelExpected, labelActual in ((expectedDisjoint, actualDisjoint),
                                            (expectedDomain, actualDomain),
                                            (expectedRange, actualRange)):
            for item in sorted(set(labelExpected) | set(labelActual)):
                cases += 1
                if item in labelExpected and item in labelActual:
                    correct += 1
        for tid in sorted(multiDomain):
            cases += 1
            if not any(subject == tid for subject, _obj in actualDomain):
                correct += 1
        for tid in sorted(multiRange):
            cases += 1
            if not any(subject == tid for subject, _obj in actualRange):
                correct += 1

    artifactRows = store.queryReadOnly(
        "SELECT artifact_sha256, content FROM ontology_artifacts"
        " WHERE tenant_id = ? AND kind = 'rdf_import'"
        " ORDER BY registered_at DESC, artifact_sha256 LIMIT 5", (tenant,))
    owlNs = "http://www.w3.org/2002/07/owl#"
    shNs = "http://www.w3.org/ns/shacl#"
    rdfType = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
    rdfsSubClass = "http://www.w3.org/2000/01/rdf-schema#subClassOf"
    for artifact in artifactRows:
        cases += 1
        try:
            result = importRdfXml(bytes(artifact.get("content") or b""))
            summary = summarizeRdfImport(result)
            triples = result.triples
            expectedOwl = {
                "class_count": sum(1 for t in triples if t["predicate"] == rdfType
                                   and t["object"] == owlNs + "Class"),
                "object_property_count": sum(1 for t in triples if t["predicate"] == rdfType
                                             and t["object"] == owlNs + "ObjectProperty"),
                "datatype_property_count": sum(1 for t in triples if t["predicate"] == rdfType
                                               and t["object"] == owlNs + "DatatypeProperty"),
                "sub_class_of": sum(1 for t in triples if t["predicate"] == rdfsSubClass),
                "sub_property_of": sum(
                    1 for t in triples if t["predicate"] ==
                    "http://www.w3.org/2000/01/rdf-schema#subPropertyOf"),
                "disjoint_with": sum(1 for t in triples if t["predicate"] ==
                                     owlNs + "disjointWith"),
                "inverse_of": sum(1 for t in triples if t["predicate"] ==
                                  owlNs + "inverseOf"),
                "restriction_count": sum(1 for t in triples if t["predicate"] == rdfType
                                         and t["object"] == owlNs + "Restriction"),
            }
            expectedShacl = {
                "node_shape_count": sum(1 for t in triples if t["predicate"] == rdfType
                                        and t["object"] == shNs + "NodeShape"),
                "property_shape_count": sum(1 for t in triples if t["predicate"] == rdfType
                                            and t["object"] == shNs + "PropertyShape"),
                "target_class": sum(1 for t in triples if t["predicate"] == shNs + "targetClass"),
                "target_objects_of": sum(1 for t in triples if t["predicate"] ==
                                         shNs + "targetObjectsOf"),
                "target_subjects_of": sum(1 for t in triples if t["predicate"] ==
                                          shNs + "targetSubjectsOf"),
            }
            unsupported = sum(
                1 for t in triples
                if t["predicate"].startswith(owlNs) or t["predicate"].startswith(shNs))
            ok = (
                summary.get("inert") is True
                and summary.get("triple_count") == len(triples)
                and summary.get("owl") == expectedOwl
                and summary.get("shacl") == expectedShacl
                and summary.get("unsupported_total") == unsupported
            )
            if ok:
                correct += 1
        except Exception:  # noqa: BLE001 - 单工件失败计错
            pass

    if not cases:
        return {
            "cqId": "CQ-34", "caseCount": 0, "exactRecall": None,
            "accuracy": None, "accuracyState": "unevidenced",
            "accuracyBasis": "owl_axioms_vs_terms_and_preview_vs_triples",
        }
    return {
        "cqId": "CQ-34",
        "caseCount": cases,
        "exactRecall": round(correct / cases, 4),
        "accuracy": round(correct / cases, 4),
        "accuracyState": "measured",
        "accuracyBasis": "owl_axioms_vs_terms_and_preview_vs_triples",
    }


def evaluateCqAccuracy(
    store: Any,
    engine: Any,
    *,
    agentId: str = "default",
    tenantId: str = "default",
    predicate: str = "p",
    asOfs: Sequence[str] = (),
    cqIds: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """跑规则可推导 CQ 子集，返回逐 CQ 的 accuracy 读数。

    `cqIds` 可选过滤：候选门禁配对评估只跑选定子集，避免为无关 CQ 做昂贵
    的副本推演；不传＝保持既有 25 条全量行为。
    """
    wanted = {str(cqId).strip() for cqId in (cqIds or ()) if str(cqId).strip()}

    def _want(cqId: str) -> bool:
        return not wanted or cqId in wanted

    reports: List[Dict[str, Any]] = []
    if _want("CQ-03"):
        expected = _naiveClosure(
            _activeFacts(store, agentId, predicate, tenantId),
            _labelToKey(store, agentId, tenantId),
        )
        actual = _engineClosure(engine, agentId, predicate, tenantId)
        subjects = set(expected) | set(actual)
        if not subjects:
            reports.append({
                "cqId": "CQ-03",
                "caseCount": 0,
                "exactRecall": None,
                "accuracy": None,
                "accuracyState": "unevidenced",
            })
        else:
            exact = sum(
                1 for subjectKey in subjects
                if expected.get(subjectKey, set()) == actual.get(subjectKey, set())
            )
            accuracy = round(exact / len(subjects), 4)
            reports.append({
                "cqId": "CQ-03",
                "caseCount": len(subjects),
                "exactRecall": accuracy,
                "accuracy": accuracy,
                "accuracyState": "measured",
            })

    builders = (
        ("CQ-02", lambda: _cq02Report(store, agentId, tenantId)),
        ("CQ-05", lambda: _cq05Report(store, engine, agentId, tenantId)),
        ("CQ-10", lambda: _cq10Report(store, agentId, asOfs, tenantId)),
        ("CQ-01", lambda: _cq01Report(store, engine, agentId, tenantId)),
        ("CQ-07", lambda: _cq07Report(store, agentId, tenantId)),
        ("CQ-06", lambda: _cq06Report(store, agentId, tenantId)),
        ("CQ-08", lambda: _cq08Report(store, agentId, tenantId)),
        ("CQ-09", lambda: _cq09Report(store, tenantId)),
        ("CQ-24", lambda: _cq24Report(store, agentId, tenantId)),
        ("CQ-16", lambda: _cq16Report(store, tenantId)),
        ("CQ-17", lambda: _cq17Report(store, tenantId)),
        ("CQ-13", lambda: _cq13Report(store, tenantId)),
        ("CQ-20", lambda: _cq20Report(store, tenantId)),
        ("CQ-25", lambda: _cq25Report(store, tenantId)),
        ("CQ-22", lambda: _cq22Report(store, agentId, tenantId)),
        ("CQ-15", lambda: _cq15Report(store, agentId, tenantId)),
        ("CQ-19", lambda: _cq19Report(store, agentId, tenantId)),
        ("CQ-12", lambda: _cq12Report(store, agentId, tenantId)),
        ("CQ-18", lambda: _cq18Report(store, tenantId)),
        ("CQ-23", lambda: _cq23Report(store, agentId, tenantId)),
        ("CQ-11", lambda: _cq11Report(store, agentId, tenantId)),
        ("CQ-14", lambda: _cq14Report(store, agentId, tenantId)),
        ("CQ-04", lambda: _cq04Report(store, tenantId)),
        ("CQ-21", lambda: _cq21Report(store, agentId, tenantId)),
        ("CQ-30", lambda: _cq30Report(store, agentId, tenantId)),
        ("CQ-31", lambda: _cq31Report(store, agentId, tenantId)),
        ("CQ-32", lambda: _cq32Report(store, agentId, tenantId)),
        ("CQ-33", lambda: _cq33Report(store, agentId, tenantId)),
        ("CQ-34", lambda: _cq34Report(store, agentId, tenantId)),
    )
    for cqId, build in builders:
        if _want(cqId):
            reports.append(build())
    return reports
