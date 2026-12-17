# -*- coding: utf-8 -*-
"""O1 模拟生产域真值：一个临时 ontology 域跨 CQ 对拍。

只用于观察管道：临时库 + 真 gate/engine/账本/状态机；预期答案由本模块
fixture 给出，标记 `simulated=true`，不写生产 CQ 矩阵、不冒充产品正确率。
覆盖 CQ-02/03/05/06/13；CQ-01/10 另有独立 oracle。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from neurova.knowledge.derivation_citation import annotateDerivations
from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

SIMULATED_SOURCE = "simulated-domain-v1"
TRANSITIVE = [
    {"atom": "located_in", "subject": "X", "object": "Z"},
    {"atom": "located_in", "subject": "Z", "object": "Y"},
]


class _ToolRecorder:
    def __init__(self) -> None:
        self.calls: List[Any] = []

    async def execute(self, tool_name: str, params: Dict[str, Any]):
        self.calls.append((tool_name, params))
        return {"success": True, "result": "ok"}


def _admit(gate, subject: str, predicate: str, obj: str, **kwargs) -> str:
    content = "%s %s %s" % (subject, predicate, obj)
    return gate.admit(
        AdmissionRequest(
            agentId="default",
            subjectLabel=subject,
            predicateTermId=predicate,
            objectTerm=obj,
            content=content,
            assertions=[{
                "actorType": "pipeline",
                "actorId": "simulated-domain",
                "mediumRef": "sim:domain",
                "statementText": content,
            }],
            **kwargs,
        ),
        allowPendingSegments=True,
    ).factId


def buildSimulatedDomain(store: Any) -> Dict[str, Any]:
    """建域并返回 engine/事实 id/期望答案；调用方负责临时库生命周期。"""
    registry = OntologyTermRegistry(store)
    registry.register("orders", "concept", label="订单")
    registry.register("QualifiedOrder", "concept", label="合格订单")
    registry.register("warehouse", "concept", label="仓库")
    registry.register("located_in", "relation")
    registry.register("ships_to", "relation")
    registry.register("has_state", "relation", cardinality=1)
    registry.register(
        "stores", "relation",
        qualifierSchema={"allowed": {"capacity": {"type": "number"}}},
    )
    registry.register("stock_level", "relation")
    gate = productionAdmissionGate(store)

    o1Ships = _admit(gate, "O1", "ships_to", "C1")
    _o2Old = _admit(
        gate, "O2", "ships_to", "C1",
        validFrom="2026-01-01T00:00:00+00:00",
        validUntil="2026-02-01T00:00:00+00:00",
    )
    _o2New = _admit(
        gate, "O2", "ships_to", "C2",
        validFrom="2026-02-01T00:00:00+00:00",
    )
    c1Located = _admit(gate, "C1", "located_in", "RegionA")
    regionLocated = _admit(gate, "RegionA", "located_in", "RegionRoot")
    o1State = _admit(gate, "O1", "has_state", "paid")
    _w1 = _admit(gate, "W1", "stores", "100")
    _w2 = _admit(gate, "W2", "stores", "50")

    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    engine.registerRule(
        "located_in_transitive", "located_in", TRANSITIVE,
        materialization="enforce",
    )
    engine.registerRule(
        "qualified_order", "is_a",
        [
            {"atom": "has_state", "subject": "X", "objectConst": "paid"},
            {"atom": "ships_to", "subject": "X", "objectConst": "C1"},
        ],
        headObjectConst="QualifiedOrder",
        materialization="enforce",
    )
    engine.fireAll(agentId="default")

    o1Key = store.resolveSubjectKey("default", "O1")
    registry.assignSubjectType(o1Key, "orders")
    registry.assignSubjectType(
        store.resolveSubjectKey("default", "W1"), "warehouse"
    )
    registry.assignSubjectType(
        store.resolveSubjectKey("default", "W2"), "warehouse"
    )
    registry.assignSubjectType(
        store.resolveSubjectKey("default", "O2"), "orders"
    )
    StateMachineRegistry(store).register(
        termId="orders",
        tenantId="default",
        states=["created", "paid", "shipped", "cancelled"],
        transitions=[
            {"from": "created", "to": "paid"},
            {"from": "paid", "to": "shipped"},
            {"from": "paid", "to": "cancelled"},
        ],
        initialState="created",
    )
    from neurova.knowledge.ontology.function_registry import FunctionRegistry

    FunctionRegistry(store).register(
        functionId="stock_level_fn",
        tenantId="default",
        exprText='sum(facts("stores", {"subject_key": "$subject"}))',
        outputPredicate="stock_level",
        inputBindings={"subject": "仓库"},
        materialization="observe",
    )
    from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore

    RelationCandidateStore(store).record(
        "default", "发货",
        sourceEntryId="sim:entry", sourceText="订单发货",
    )
    from neurova.knowledge.ontology.action_registry import ActionRegistry

    ActionRegistry(store).upsert(
        actionId="ship_order",
        label="发货",
        precondition={"facts": [{
            "predicate": "has_state",
            "subjectParam": "order",
            "op": "equals",
            "value": "paid",
        }]},
        impact=["has_state"],
        stateChange={"subjectParam": "order", "toState": "shipped"},
        boundTool="noop_tool",
        riskTier="medium",
        registeredTools=["noop_tool"],
    )
    return {
        "engine": engine,
        "factIds": {
            "o1Ships": o1Ships,
            "c1Located": c1Located,
            "regionLocated": regionLocated,
            "o1State": o1State,
        },
        "expected": {
            "CQ-01": ["O1"],
            "CQ-02": {"ships_to", "has_state"},
            "CQ-03": {
                "C1": {"RegionA", "RegionRoot"},
                "RegionA": {"RegionRoot"},
            },
            "CQ-04": ["发货"],
            "CQ-05": {c1Located, regionLocated},
            "CQ-06": [True, False],
            "CQ-08": [["pipeline", "simulated-domain", "sim:domain"]],
            "CQ-10": {
                "2026-01-15T00:00:00+00:00": ["C1"],
                "2026-03-01T00:00:00+00:00": ["C2"],
            },
            "CQ-12": {"W1": 100.0, "W2": 50.0},
            "CQ-13": ["cancelled", "shipped"],
            "CQ-14": {
                "added": [
                    ["C1", "located_in", "RegionZ"],
                    ["RegionA", "located_in", "RegionZ"],
                    ["W1", "stock_level", "100"],
                    ["W2", "stock_level", "50"],
                ],
                "removed": [],
            },
            "CQ-15": {
                "O1": {"calls": 1, "rejected": False},
                "O2": {"calls": 0, "rejected": True},
            },
        },
    }


def _directRelations(store: Any, subjectKey: str) -> set:
    return {
        str(row.get("predicate_term_id") or "")
        for row in store.factsForSubject(subjectKey)
        if not (row.get("qualifier") or {}).get("derived_by")
    }


def _closureByLabel(store: Any, engine: Any, predicate: str) -> Dict[str, set]:
    labelByKey = {}
    for subjectKey, _obj in engine.transitiveClosure("default", predicate):
        subject = store.subjectFor(subjectKey) or {}
        labelByKey[subjectKey] = str(subject.get("canonical_label") or "")
    closure: Dict[str, set] = {}
    for subjectKey, obj in engine.transitiveClosure("default", predicate):
        label = labelByKey.get(subjectKey) or ""
        if label:
            closure.setdefault(label, set()).add(str(obj))
    return closure


def _derivedFactId(store: Any, engine: Any) -> str:
    c1Key = store.resolveSubjectKey("default", "C1")
    for row in store.factsForSubject(c1Key):
        if (
            row.get("predicate_term_id") == "located_in"
            and row.get("object_term") == "RegionRoot"
            and (row.get("qualifier") or {}).get("derived_by")
        ):
            return str(row["fact_id"])
    raise AssertionError("模拟域未推出 C1 located_in RegionRoot")


def evaluateSimulatedDomain(store: Any, context: Dict[str, Any]) -> Dict[str, Any]:
    engine = context["engine"]
    expected = context["expected"]
    factIds = context["factIds"]
    actual: Dict[str, Any] = {}

    from neurova.benchmark.cq_accuracy import evaluateCqAccuracy

    auto = evaluateCqAccuracy(
        store, engine,
        agentId="default",
        predicate="located_in",
        asOfs=(
            "2026-01-15T00:00:00+00:00",
            "2026-03-01T00:00:00+00:00",
        ),
    )
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    derivedQualified = store.queryReadOnly(
        "SELECT f.subject_key FROM knowledge_facts f"
        " WHERE f.agent_id = 'default' AND f.predicate_term_id = 'is_a'"
        " AND f.object_term = 'QualifiedOrder' AND " + currentClause
        + " AND f.record_kind = 'triple'",
        tuple(currentParams),
    )
    actual["CQ-01"] = sorted(
        str((store.subjectFor(str(row["subject_key"])) or {}).get("canonical_label") or "")
        for row in derivedQualified
    )
    actual["CQ-02"] = _directRelations(
        store, store.resolveSubjectKey("default", "O1")
    )
    actual["CQ-03"] = _closureByLabel(store, engine, "located_in")
    from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore

    actual["CQ-04"] = sorted(
        str(row["surface"])
        for row in RelationCandidateStore(store).list(status="pending")
    )
    derivedId = _derivedFactId(store, engine)
    actual["CQ-05"] = {
        str(row["premise_fact_id"])
        for row in store._derivationLedger.premisesOf(derivedId)
    }
    actual["CQ-08"] = sorted(
        [
            str(row["actor_type"]), str(row["actor_id"]),
            str(row["medium_ref"]),
        ]
        for row in store.queryReadOnly(
            "SELECT actor_type, actor_id, medium_ref"
            " FROM knowledge_assertions WHERE fact_id = ?",
            (factIds["o1Ships"],),
        )
    )
    annotated = annotateDerivations([
        {"lineage_id": derivedId},
        {"lineage_id": factIds["c1Located"]},
    ], store)
    actual["CQ-06"] = [
        bool((row.get("derivation") or {}).get("derived")) for row in annotated
    ]
    o2Key = store.resolveSubjectKey("default", "O2")
    actual["CQ-10"] = {}
    for asOf in expected["CQ-10"]:
        rows = store.factsBitemporal(
            "default", predicate="ships_to", asOf=asOf
        )
        actual["CQ-10"][asOf] = sorted({
            str(row["object_term"]) for row in rows
            if row.get("subject_key") == o2Key
        })
    from neurova.knowledge.ontology.function_engine import FunctionEngine

    functionEngine = FunctionEngine(store)
    actual["CQ-12"] = {}
    for subject in expected["CQ-12"]:
        result = functionEngine.dryEval(
            "stock_level_fn", subject=subject, tenantId="default"
        )
        actual["CQ-12"][subject] = float(result["value"])
    machine = StateMachineRegistry(store).get("orders") or {}
    actual["CQ-13"] = sorted(
        str(item.get("to"))
        for item in (machine.get("transitions") or [])
        if str(item.get("from")) == "paid"
    )
    from neurova.knowledge.ontology.simulation import runSimulation

    simulation = runSimulation(
        store,
        scope={"agentId": "default", "tenantId": "default"},
        hypotheses={"facts": [{
            "subjectLabel": "RegionA",
            "predicateTermId": "located_in",
            "objectTerm": "RegionZ",
        }]},
    )
    added = set()
    for row in simulation["diff"]["added"]:
        subjectKey = str(row.get("subject_key") or "")
        subject = store.subjectFor(subjectKey) or {}
        label = str(subject.get("canonical_label") or subjectKey)
        added.add((
            label, str(row.get("predicate_term_id") or ""),
            str(row.get("object_term") or ""),
        ))
    actual["CQ-14"] = {
        "added": sorted([list(item) for item in added]),
        "removed": [],
    }
    from neurova.knowledge.ontology.action_registry import ActionRegistry
    from neurova.knowledge.ontology.action_runtime import (
        ActionPreconditionError,
        executeAction,
    )

    actionRow = next(
        row for row in ActionRegistry(store).list()
        if str(row.get("action_id") or "") == "ship_order"
    )
    actual["CQ-15"] = {}
    for order in expected["CQ-15"]:
        executor = _ToolRecorder()
        rejected = False
        try:
            asyncio.run(executeAction(
                actionRow, {"order": order}, executor,
                store=store, agentId="default", tenantId="default",
                machineRegistry=StateMachineRegistry(store),
            ))
        except ActionPreconditionError:
            rejected = True
        actual["CQ-15"][order] = {
            "calls": len(executor.calls), "rejected": rejected,
        }

    cases: List[Dict[str, Any]] = []
    for cqId in (
        "CQ-01", "CQ-02", "CQ-03", "CQ-04", "CQ-05", "CQ-06",
        "CQ-08", "CQ-10", "CQ-12", "CQ-13", "CQ-14", "CQ-15",
    ):
        cases.append({
            "cqId": cqId,
            "expected": expected[cqId],
            "actual": actual[cqId],
            "exact": actual[cqId] == expected[cqId],
        })
    passed = sum(1 for case in cases if case["exact"])
    return {
        "source": SIMULATED_SOURCE,
        "simulated": True,
        "caseCount": len(cases),
        "passed": passed,
        "accuracy": round(passed / len(cases), 4) if cases else None,
        "cases": cases,
        # 同一模拟域再跑生产 oracle 本体，证明 CQ-01/02/03/05/10 自动读数可用。
        "auto": auto,
    }


SIMULATED_ASOFS = (
    "2026-01-15T00:00:00+00:00",
    "2026-03-01T00:00:00+00:00",
)


def simulatedProductionRows(
    store: Any, context: Dict[str, Any], *, agentId: str = "default"
) -> Dict[str, Any]:
    """在模拟生产域上跑**全量 CQ 矩阵读面**（CQ_TRACE_ROWS 全行），含 CQ-01/10 状态。

    只读、`simulated=true`；不写生产矩阵，生产库仍按真实样本三态报。
    """
    from neurova.knowledge.ontology.cq_matrix import cqTraceRowsWithAccuracy

    rows = cqTraceRowsWithAccuracy(
        store, context["engine"],
        agentId=agentId,
        predicate="located_in",
        asOfs=SIMULATED_ASOFS,
    )
    return {"simulated": True, "source": SIMULATED_SOURCE, "rows": rows}


__all__ = [
    "SIMULATED_SOURCE",
    "buildSimulatedDomain",
    "evaluateSimulatedDomain",
    "simulatedProductionRows",
]
