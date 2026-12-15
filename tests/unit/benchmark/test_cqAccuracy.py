# -*- coding: utf-8 -*-
"""O1 CQ 自动正确率：规则可推导子集用独立 oracle 对拍真实引擎。

CQ-03（传递闭包）的 expected 不再由人工填写：用 Python 朴素 BFS 从同一批
active 事实算出期望，再与 `ForwardChainingEngine.transitiveClosure` 的 SQL
CTE 结果逐主体比对。两者不一致即 accuracy 下降，人工只需校准异常项。
"""
from __future__ import annotations

import pytest

from neurova.benchmark.cq_accuracy import evaluateCqAccuracy
from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.term_registry import IS_A_PREDICATE, OntologyTermRegistry


@pytest.fixture
def kb(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq_auto.db"))
    registry = OntologyTermRegistry(store)
    registry.register("p", "relation")
    gate = productionAdmissionGate(store)
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)

    def admit(subject, obj):
        content = f"{subject} p {obj}"
        gate.admit(
            AdmissionRequest(
                agentId="default", subjectLabel=subject, predicateTermId="p",
                objectTerm=obj, content=content,
                assertions=[{
                    "actorType": "pipeline", "actorId": "unit",
                    "mediumRef": "unit:cq", "statementText": content,
                }],
            ),
            allowPendingSegments=True,
        )

    admit("A", "B")
    admit("B", "C")
    yield store, engine
    store.close()


def testTransitiveClosureMatchesIndependentOracle(kb):
    store, engine = kb

    reports = evaluateCqAccuracy(store, engine)

    cq03 = next(item for item in reports if item["cqId"] == "CQ-03")
    assert cq03["accuracyState"] == "measured"
    assert cq03["caseCount"] == 2
    assert cq03["accuracy"] == 1.0


def testTenantIsolationKeepsCqOraclesInTheirTenant(tmp_path):
    """CQ oracle 必须按租户取数；他租户事实不得把本租户从 unevidenced 抬成 measured。"""
    store = KnowledgeFactStore(str(tmp_path / "cq_tenant.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    keyA = store.upsertSubject("default", "A", tenantId="t1")
    store.upsertFact("default", keyA, "p", "B", "A p B", tenantId="t1")
    keyB = store.upsertSubject("default", "B", tenantId="t1")
    store.upsertFact("default", keyB, "p", "C", "B p C", tenantId="t1")

    t1 = next(item for item in evaluateCqAccuracy(
        store, engine, tenantId="t1", predicate="p") if item["cqId"] == "CQ-03")
    t2 = next(item for item in evaluateCqAccuracy(
        store, engine, tenantId="t2", predicate="p") if item["cqId"] == "CQ-03")

    assert t1["accuracyState"] == "measured"
    assert t2["accuracyState"] == "unevidenced", "t2 没有事实，不得读 t1 的闭包"
    store.close()


def testEngineMismatchDropsAccuracy(kb, monkeypatch):
    store, engine = kb
    monkeypatch.setattr(
        engine, "transitiveClosure",
        lambda agentId, predicate, **kwargs: [("broken", "answer")],
    )

    reports = evaluateCqAccuracy(store, engine)

    cq03 = next(item for item in reports if item["cqId"] == "CQ-03")
    assert cq03["accuracyState"] == "measured"
    assert cq03["accuracy"] == 0.0


def testDirectRelationsMatchFactsForSubject(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq02.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    keyA = store.upsertSubject("default", "A")
    store.upsertSubject("default", "B")
    store.upsertFact("default", keyA, "p", "B", "A p B")
    store.upsertFact("default", keyA, "q", "B", "A q B")

    reports = evaluateCqAccuracy(store, engine)

    cq02 = next(item for item in reports if item["cqId"] == "CQ-02")
    assert cq02["accuracyState"] == "measured"
    assert cq02["accuracy"] == 1.0
    assert cq02["caseCount"] == 1
    store.close()


def testDirectRelationMismatchDropsAccuracy(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "cq02bad.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    keyA = store.upsertSubject("default", "A")
    store.upsertFact("default", keyA, "p", "B", "A p B")
    store.upsertFact("default", keyA, "q", "B", "A q B")
    original = store.factsForSubject
    monkeypatch.setattr(
        store, "factsForSubject",
        lambda subjectKey: [
            row for row in original(subjectKey)
            if row["predicate_term_id"] != "q"
        ],
    )

    reports = evaluateCqAccuracy(store, engine)

    cq02 = next(item for item in reports if item["cqId"] == "CQ-02")
    assert cq02["accuracy"] == 0.0
    store.close()


def testDerivationPremisesMatchRelayOracle(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq05.db"))
    keyA = store.upsertSubject("default", "A")
    store.upsertSubject("default", "B")
    store.upsertFact("default", keyA, "p", "B", "A p B")
    keyB = store.resolveSubjectKey("default", "B")
    store.upsertFact("default", keyB, "p", "C", "B p C")
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    engine.registerRule(
        "p_transitive", "p",
        [{"atom": "p", "subject": "X", "object": "Z"},
         {"atom": "p", "subject": "Z", "object": "Y"}],
        materialization="enforce",
    )
    engine.fireAll(agentId="default")

    reports = evaluateCqAccuracy(store, engine)

    cq05 = next(item for item in reports if item["cqId"] == "CQ-05")
    assert cq05["accuracyState"] == "measured"
    assert cq05["accuracy"] == 1.0
    assert cq05["caseCount"] >= 1
    store.close()


def testDerivationOracleAcceptsMultipleIndependentProofs(tmp_path):
    """同一结论有两条独立证明时，账本按前提记边会留下两对边的并集。

    A→B→D 与 A→C→D 都推出 A p D：账本 4 条前提边是两组合法证明的并集，
    不是单组前提。CQ-05 必须认这种多证明形态，否则把有效推导误判成不一致。
    """
    store = KnowledgeFactStore(str(tmp_path / "cq05multi.db"))
    for subject, obj in (("A", "B"), ("A", "C"), ("B", "D"), ("C", "D")):
        key = store.upsertSubject("default", subject)
        store.upsertFact("default", key, "p", obj, "%s p %s" % (subject, obj))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    engine.registerRule(
        "p_transitive", "p",
        [{"atom": "p", "subject": "X", "object": "Z"},
         {"atom": "p", "subject": "Z", "object": "Y"}],
        materialization="enforce",
    )
    engine.fireAll(agentId="default")

    reports = evaluateCqAccuracy(store, engine)

    cq05 = next(item for item in reports if item["cqId"] == "CQ-05")
    assert cq05["accuracyState"] == "measured"
    assert cq05["accuracy"] == 1.0, "两组合法证明的并集应视为一致"
    store.close()


def testDerivationPremiseMismatchDropsAccuracy(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "cq05bad.db"))
    keyA = store.upsertSubject("default", "A")
    store.upsertFact("default", keyA, "p", "B", "A p B")
    keyB = store.upsertSubject("default", "B")
    store.upsertFact("default", keyB, "p", "C", "B p C")
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    engine.registerRule(
        "p_transitive", "p",
        [{"atom": "p", "subject": "X", "object": "Z"},
         {"atom": "p", "subject": "Z", "object": "Y"}],
        materialization="enforce",
    )
    engine.fireAll(agentId="default")
    monkeypatch.setattr(
        store._derivationLedger, "premisesOf", lambda derivedFactId: []
    )

    reports = evaluateCqAccuracy(store, engine)

    cq05 = next(item for item in reports if item["cqId"] == "CQ-05")
    assert cq05["accuracy"] == 0.0
    store.close()


def testBitemporalOracleMatchesFactsBitemporal(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq10.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    key = store.upsertSubject("default", "A")
    store.upsertFact(
        "default", key, "p", "B", "A p B",
        validFrom="2025-01-01T00:00:00+00:00",
        validUntil="2026-01-01T00:00:00+00:00",
    )
    store.upsertFact("default", key, "p", "C", "A p C")

    reports = evaluateCqAccuracy(
        store, engine,
        asOfs=("2025-06-01T00:00:00+00:00", "2026-06-01T00:00:00+00:00"),
    )

    cq10 = next(item for item in reports if item["cqId"] == "CQ-10")
    assert cq10["accuracyState"] == "measured"
    assert cq10["accuracy"] == 1.0
    assert cq10["caseCount"] == 2
    store.close()


def testBitemporalMismatchDropsAccuracy(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "cq10bad.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    key = store.upsertSubject("default", "A")
    store.upsertFact(
        "default", key, "p", "B", "A p B",
        validFrom="2025-01-01T00:00:00+00:00",
        validUntil="2026-01-01T00:00:00+00:00",
    )
    monkeypatch.setattr(store, "factsBitemporal", lambda *a, **k: [])

    reports = evaluateCqAccuracy(
        store, engine,
        asOfs=("2025-06-01T00:00:00+00:00",),
    )

    cq10 = next(item for item in reports if item["cqId"] == "CQ-10")
    assert cq10["accuracy"] == 0.0
    store.close()


def _conditionKb(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq01.db"))
    registry = OntologyTermRegistry(store)
    registry.registerMany([
        {"termId": "Order", "kind": "concept"},
        {"termId": "HighRiskOrder", "kind": "concept"},
        {"termId": "hasRiskLevel", "kind": "relation"},
    ])
    gate = productionAdmissionGate(store)

    def admit(subject, predicate, obj):
        content = "%s %s %s" % (subject, predicate, obj)
        gate.admit(AdmissionRequest(
            agentId="default", subjectLabel=subject, predicateTermId=predicate,
            objectTerm=obj, content=content,
            assertions=[{
                "actorType": "pipeline", "actorId": "unit",
                "mediumRef": "unit:cq01", "statementText": content,
            }],
        ), allowPendingSegments=True)

    for label, level in (("订单D01", "High"), ("订单D02", "Low")):
        admit(label, IS_A_PREDICATE, "Order")
        admit(label, "hasRiskLevel", level)
        registry.assignSubjectType(store.resolveSubjectKey("default", label), "Order")
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    engine.registerRule(
        "high_risk_order", IS_A_PREDICATE,
        [{"atom": IS_A_PREDICATE, "subject": "X", "objectConst": "Order"},
         {"atom": "hasRiskLevel", "subject": "X", "objectConst": "High"}],
        headObjectConst="HighRiskOrder",
    )
    return store, engine


def testConditionClassOracleMatchesDerivedFacts(tmp_path):
    store, engine = _conditionKb(tmp_path)

    reports = evaluateCqAccuracy(store, engine)

    cq01 = next(item for item in reports if item["cqId"] == "CQ-01")
    assert cq01["accuracyState"] == "measured"
    assert cq01["accuracy"] == 1.0
    assert cq01["caseCount"] == 1
    store.close()


def testConditionClassMismatchDropsAccuracy(tmp_path):
    store, engine = _conditionKb(tmp_path)
    derived = [
        row for row in store.searchableFacts(agentId="default")
        if row.get("predicate_term_id") == IS_A_PREDICATE
        and row.get("object_term") == "HighRiskOrder"
    ]
    assert derived
    store.retract(derived[0]["fact_id"], reason="测试撤推导")

    reports = evaluateCqAccuracy(store, engine)

    cq01 = next(item for item in reports if item["cqId"] == "CQ-01")
    assert cq01["accuracy"] == 0.0
    store.close()


def testConditionClassWithNoInstancesIsUnevidenced(tmp_path):
    """规则已登记但无任何命中主体时，0==0 不是证据：CQ-01 必须如实报 unevidenced。"""
    store = KnowledgeFactStore(str(tmp_path / "cq01empty.db"))
    registry = OntologyTermRegistry(store)
    registry.registerMany([
        {"termId": "Order", "kind": "concept"},
        {"termId": "HighRiskOrder", "kind": "concept"},
        {"termId": "hasRiskLevel", "kind": "relation"},
    ])
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    engine.registerRule(
        "high_risk_order", IS_A_PREDICATE,
        [{"atom": IS_A_PREDICATE, "subject": "X", "objectConst": "Order"},
         {"atom": "hasRiskLevel", "subject": "X", "objectConst": "High"}],
        headObjectConst="HighRiskOrder",
    )

    reports = evaluateCqAccuracy(store, engine)

    cq01 = next(item for item in reports if item["cqId"] == "CQ-01")
    assert cq01["accuracyState"] == "unevidenced"
    assert cq01["accuracy"] is None
    store.close()


def testNoFactsIsUnevidenced(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "empty.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)

    reports = evaluateCqAccuracy(store, engine)

    cq03 = next(item for item in reports if item["cqId"] == "CQ-03")
    assert cq03["accuracyState"] == "unevidenced"
    assert cq03["accuracy"] is None
    store.close()


def testCq02IgnoresNarrativeRows(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq02narrative.db"))
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    keyA = store.upsertSubject("default", "A")
    store.upsertSubject("default", "B")
    store.upsertFact("default", keyA, "p", "B", "A p B")
    store.upsertFact(
        "default", keyA, "documented_as", "B", "A 的叙述行",
        recordKind="narrative",
    )

    reports = evaluateCqAccuracy(store, engine)

    cq02 = next(item for item in reports if item["cqId"] == "CQ-02")
    assert cq02["accuracy"] == 1.0, "叙述行不是三元关系，不得把 CQ-02 判成不一致"
    store.close()


def testSelfLoopDoesNotCountAsReachableEntity(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq_selfloop.db"))
    registry = OntologyTermRegistry(store)
    registry.register("p", "relation")
    gate = productionAdmissionGate(store)
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    for subject, obj in (("A", "B"), ("B", "C"), ("A", "A")):
        content = "%s p %s" % (subject, obj)
        gate.admit(AdmissionRequest(
            agentId="default", subjectLabel=subject, predicateTermId="p",
            objectTerm=obj, content=content,
            assertions=[{"actorType": "pipeline", "actorId": "unit",
                         "mediumRef": "unit:cq", "statementText": content}],
        ), allowPendingSegments=True)

    reports = evaluateCqAccuracy(store, engine, predicate="p")

    cq03 = next(item for item in reports if item["cqId"] == "CQ-03")
    assert cq03["accuracy"] == 1.0, "自环不是可达实体，oracle 不得把 A 自己算进闭包"
    store.close()


def testResolveTransitivePredicatePicksMostPopulated(tmp_path):
    from neurova.benchmark.cq_accuracy import resolveTransitivePredicate

    store = KnowledgeFactStore(str(tmp_path / "cq_transitive.db"))
    registry = OntologyTermRegistry(store)
    registry.register("part_of", "relation", transitive=True)
    registry.register("is_a", "relation", transitive=True)
    keyA = store.upsertSubject("default", "A")
    store.upsertSubject("default", "B")
    store.upsertFact("default", keyA, "part_of", "B", "A part_of B")

    assert resolveTransitivePredicate(store) == "part_of"
    store.close()


def testCq05IsAgentScoped(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "cq05_agents.db"))
    registry = OntologyTermRegistry(store)
    registry.register("p", "relation")
    gate = productionAdmissionGate(store)
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
    for subject, obj in (("A", "B"), ("B", "C")):
        content = "%s p %s" % (subject, obj)
        gate.admit(AdmissionRequest(
            agentId="kai", subjectLabel=subject, predicateTermId="p",
            objectTerm=obj, content=content,
            assertions=[{"actorType": "pipeline", "actorId": "unit",
                         "mediumRef": "unit:cq", "statementText": content}],
        ), allowPendingSegments=True)
    engine.registerRule(
        "p_transitive", "p",
        [{"atom": "p", "subject": "X", "object": "Z"},
         {"atom": "p", "subject": "Z", "object": "Y"}],
        materialization="enforce",
    )
    engine.fireAll(agentId="kai")

    kai = next(item for item in evaluateCqAccuracy(
        store, engine, agentId="kai", predicate="p"
    ) if item["cqId"] == "CQ-05")
    default = next(item for item in evaluateCqAccuracy(
        store, engine, agentId="default", predicate="p"
    ) if item["cqId"] == "CQ-05")

    assert kai["accuracyState"] == "measured"
    assert kai["accuracy"] == 1.0
    assert default["accuracyState"] == "unevidenced", \
        "kai 的派生行不得被 default 读面拿去对拍"
    store.close()


def testTurtleExportRoundTripIsMeasured(kb):
    store, engine = kb

    reports = evaluateCqAccuracy(store, engine)

    cq07 = next(item for item in reports if item["cqId"] == "CQ-07")
    assert cq07["accuracyState"] == "measured"
    assert cq07["caseCount"] == 2
    assert cq07["accuracy"] == 1.0
    assert cq07["accuracyBasis"] == "rdflib_facts_section_roundtrip"


def testDerivationAnnotationAndLineageAndExportAreMeasured(kb):
    store, engine = kb

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    assert reports["CQ-06"]["accuracyState"] == "measured"
    assert reports["CQ-06"]["accuracy"] == 1.0
    assert reports["CQ-08"]["accuracyState"] == "measured"
    assert reports["CQ-08"]["accuracy"] == 1.0
    assert reports["CQ-24"]["accuracyState"] == "measured"
    assert reports["CQ-24"]["caseCount"] == 4
    assert reports["CQ-24"]["accuracy"] == 1.0


def testUpperLiteParentChainsAreMeasured(tmp_path):
    from neurova.knowledge.ontology.upper_lite import seedUpperLite

    store = KnowledgeFactStore(str(tmp_path / "cq_upper.db"))
    registry = OntologyTermRegistry(store)
    seedUpperLite(registry)
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq09 = reports["CQ-09"]
    assert cq09["accuracyState"] == "measured"
    assert cq09["caseCount"] == 7
    assert cq09["accuracy"] == 1.0
    store.close()


def testDecisionChainAndPrecedentsAreMeasured(kb):
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    store, engine = kb
    ledger = DecisionLedger(store)
    ledger.recordDecision(
        "default", "shipping", "大促物流延迟", "流量激增批准延迟",
        "approved", 0.8, "admin", decisionId="d1")
    ledger.recordDecision(
        "default", "shipping", "补发登记", "延迟引发补发，批准人工登记",
        "approved", 0.8, "admin", decisionId="d2")
    ledger.linkDecisions("d1", "d2", "caused", "default", "admin")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    assert reports["CQ-16"]["accuracyState"] == "measured"
    assert reports["CQ-16"]["accuracy"] == 1.0
    assert reports["CQ-17"]["accuracyState"] == "measured"
    assert reports["CQ-17"]["accuracy"] == 1.0
    assert reports["CQ-25"]["accuracyState"] == "measured"
    assert reports["CQ-25"]["accuracy"] == 1.0


def testStateMachineGoldIsMeasured(tmp_path):
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    store = KnowledgeFactStore(str(tmp_path / "cq_state.db"))
    registry = OntologyTermRegistry(store)
    registry.register("orders", "concept")
    StateMachineRegistry(store).register(
        "orders",
        states=["created", "paid", "shipped"],
        transitions=[{"from": "created", "to": "paid"},
                     {"from": "paid", "to": "shipped"}],
        initialState="created",
    )
    engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq13 = reports["CQ-13"]
    assert cq13["accuracyState"] == "measured"
    assert cq13["accuracy"] == 1.0
    store.close()


def testBlockingCandidatePairsMatchBruteForce(kb):
    store, engine = kb
    registry = OntologyTermRegistry(store)
    registry.register("ConceptX", "concept")
    registry.register("RelationX", "relation")
    for label in ("订单A", "订单B", "发票A"):
        key = store.upsertSubject("default", label)
        registry.assignSubjectType(key, "ConceptX")
    key = store.upsertSubject("default", "订单甲")
    registry.assignSubjectType(key, "RelationX")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq20 = reports["CQ-20"]
    assert cq20["accuracyState"] == "measured"
    assert cq20["accuracy"] == 1.0


def testSparqlQueryMatchesSqlOnActivePredicate(kb):
    store, engine = kb

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq22 = reports["CQ-22"]
    assert cq22["accuracyState"] == "measured"
    assert cq22["accuracy"] == 1.0
    assert cq22["caseCount"] == 1


def testActionPreconditionGoldIsMeasured(kb):
    from neurova.knowledge.ontology.action_registry import ActionRegistry
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry as _OTR

    store, engine = kb
    registry = _OTR(store)
    registry.register("has_state", "relation")
    ActionRegistry(store).upsert(
        "ship", label="发货", boundTool="get_datetime",
        precondition={"facts": [{
            "predicate": "has_state", "subjectParam": "order",
            "op": "equals", "value": "paid",
        }]},
    )
    for label, state in (("订单P", "paid"), ("订单C", "created")):
        key = store.upsertSubject("default", label)
        store.upsertFact("default", key, "has_state", state,
                         f"{label} has_state {state}")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq15 = reports["CQ-15"]
    assert cq15["accuracyState"] == "measured"
    assert cq15["accuracy"] == 1.0
    assert cq15["caseCount"] >= 2


def testCommunityDetectionMatchesIndependentReference(kb):
    store, engine = kb
    registry = OntologyTermRegistry(store)
    registry.register("linked", "relation")
    for label in ("N1", "N2", "N3"):
        key = store.upsertSubject("default", label)
        store.upsertFact("default", key, "linked", "hub",
                         f"{label} linked hub")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq19 = reports["CQ-19"]
    assert cq19["accuracyState"] == "measured"
    assert cq19["accuracy"] == 1.0
    assert cq19["caseCount"] == 1


def testFunctionSumMatchesSqlSum(kb):
    from neurova.knowledge.ontology.function_registry import FunctionRegistry

    store, engine = kb
    registry = OntologyTermRegistry(store)
    registry.register("stores_live", "relation")
    registry.register("total_live", "relation")
    FunctionRegistry(store).register(
        "sum_fn", exprText='sum(facts("stores_live"))',
        outputPredicate="total_live",
        inputBindings={"subject": "subject"},
    )
    for label, value in (("W1", "100"), ("W2", "50")):
        key = store.upsertSubject("default", label)
        store.upsertFact("default", key, "stores_live", value,
                         f"{label} stores_live {value}")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq12 = reports["CQ-12"]
    assert cq12["accuracyState"] == "measured"
    assert cq12["accuracy"] == 1.0
    assert cq12["caseCount"] >= 1


def testChunkStrategyMatchesIndependentSplit(kb):
    from neurova.knowledge.chunk_dispatch import ChunkStrategyRegistry

    store, engine = kb
    registry = OntologyTermRegistry(store)
    registry.register("document_sample", "relation")
    ChunkStrategyRegistry(store).register(
        "fixed_20", kind="fixed", params={"maxChars": 20})
    key = store.upsertSubject("default", "Doc1")
    text = "甲" * 45
    store.upsertFact("default", key, "document_sample", text,
                     f"Doc1 document_sample {text}")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq18 = reports["CQ-18"]
    assert cq18["accuracyState"] == "measured"
    assert cq18["accuracy"] == 1.0
    assert cq18["caseCount"] == 1


def testEnterpriseSourceRowsMatchIngestedFacts(kb, tmp_path):
    from neurova.knowledge.enterprise.registry import EnterpriseIngestor

    store, engine = kb
    registry = OntologyTermRegistry(store)
    registry.register("enterprise_gdp_value", "relation")
    csvPath = tmp_path / "gdp.csv"
    csvPath.write_text("COUNTRY,GDP (BILLIONS)\nAfghanistan,1.5\nAlbania,2.5\n", encoding="utf-8")
    descriptor = {
        "sourceId": "open_src", "sourceType": "file", "format": "csv",
        "columns": ["COUNTRY", "GDP (BILLIONS)"],
        "entity": "economy_gdp",
        "subject": {"template": "{COUNTRY}"},
        "predicate": {"termId": "enterprise_gdp_value"},
        "object": {"kind": "column", "column": "GDP (BILLIONS)"},
        "primary_key": "COUNTRY",
        "path": str(csvPath),
        "row_limit": 2,
    }
    ingestor = EnterpriseIngestor(store)
    ingestor.saveConfig("default", "open_src", descriptor, enabled=False)
    receipt = ingestor.ingestBatch(descriptor, [
        {"COUNTRY": "Afghanistan", "GDP (BILLIONS)": "1.5"},
        {"COUNTRY": "Albania", "GDP (BILLIONS)": "2.5"},
    ])
    assert receipt["admitted"] == 2

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq23 = reports["CQ-23"]
    assert cq23["accuracyState"] == "measured"
    assert cq23["accuracy"] == 1.0


def testShapePatternMatchesIndependentRegex(kb):
    from neurova.knowledge.ontology.shapes import ShapeRegistry

    store, engine = kb
    registry = OntologyTermRegistry(store)
    registry.register("gdp_billions", "relation")
    ShapeRegistry(store).register(
        "default", "gdp_numeric", "relation", "pattern",
        {"pattern": r"^\d+(\.\d+)?$"},
        targetTermId="gdp_billions", severity="violation",
        message="GDP must be numeric",
    )

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq11 = reports["CQ-11"]
    assert cq11["accuracyState"] == "measured"
    assert cq11["accuracy"] == 1.0


def testSimulationDiffMatchesIndependentExpectation(kb):
    store, engine = kb
    registry = OntologyTermRegistry(store)
    registry.register("document_sample", "relation")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq14 = reports["CQ-14"]
    assert cq14["accuracyState"] == "measured"
    assert cq14["accuracy"] == 1.0
    assert cq14["caseCount"] == 1


def testRelationCandidateQueueInvariantsAreMeasured(kb):
    from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore

    store, engine = kb
    RelationCandidateStore(store).record(
        "default", "has_code", sourceEntryId="doc-1",
        sourceText="Afghanistan has_code AFG")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq04 = reports["CQ-04"]
    assert cq04["accuracyState"] == "measured"
    assert cq04["accuracy"] == 1.0
    assert cq04["caseCount"] == 1


def testSemiNaiveTransitiveClosureMatchesExpected(kb):
    store, engine = kb
    registry = OntologyTermRegistry(store)
    for concept in ("Agent", "Continuant", "Entity"):
        registry.register(concept, "concept")

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(store, engine)}

    cq21 = reports["CQ-21"]
    assert cq21["accuracyState"] == "measured"
    assert cq21["accuracy"] == 1.0
    assert cq21["caseCount"] == 1
