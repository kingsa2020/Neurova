# -*- coding: utf-8 -*-
"""O1 前置：`FactExclusion` 只读排除（掩码不删生产）。

红线判据：
- 空排除不改变 SQL/参数；
- `proveGoal`/`explainGoal` 传排除后，被排事实不得作为证明依据；
- 派生事实是独立 active 行，只排前提仍可能从派生行直接证明——基准必须把
  派生闭包一并排除（本文件把该行为钉死，防止把泄漏当补全成功）。
"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import FactExclusion, KnowledgeFactStore
from neurova.knowledge.ontology.abduction import explainGoal
from neurova.knowledge.ontology.backward_chaining import proveGoal
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry
from neurova.benchmark.ontology_completion import derivedClosure


def _admit(gate, subject, predicate, obj):
    content = "%s %s %s" % (subject, predicate, obj)
    return gate.admit(
        AdmissionRequest(
            agentId="default",
            subjectLabel=subject,
            predicateTermId=predicate,
            objectTerm=obj,
            content=content,
            assertions=[
                {
                    "actorType": "pipeline",
                    "actorId": "unit",
                    "mediumRef": "unit:test",
                    "statementText": content,
                }
            ],
        ),
        allowPendingSegments=True,
    ).factId


@pytest.fixture
def kb(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "exclude.db"))
    registry = OntologyTermRegistry(store)
    for term in ("instance_of", "is_a"):
        registry.register(term, "relation")
    gate = productionAdmissionGate(store)
    engine = ForwardChainingEngine(
        store, gateFactory=lambda st: productionAdmissionGate(st)
    )
    yield store, gate, engine
    store.close()


_RULE = [
    {"atom": "instance_of", "subject": "X", "object": "Z"},
    {"atom": "is_a", "subject": "Z", "object": "Y"},
]


def _seed(kb):
    store, gate, engine = kb
    premiseA = _admit(gate, "甲", "instance_of", "丙")
    premiseB = _admit(gate, "丙", "is_a", "乙")
    engine.registerRule(
        "is_a_via_instance", "is_a", _RULE, materialization="enforce"
    )
    derived = engine.fireAll(agentId="default")["derived"]
    assert len(derived) == 1
    return store, premiseA, premiseB, derived[0]


def testFactExclusionEmptyIsNoop():
    exclusion = FactExclusion()

    clause, params = exclusion.whereClause("f")

    assert clause == ""
    assert params == []


def testFactExclusionNormalizesAndSortsIds():
    exclusion = FactExclusion.of(["b", "a", "b", ""])

    clause, params = exclusion.whereClause("f")

    assert clause == "f.fact_id NOT IN (?,?)"
    assert params == ["a", "b"]


def testDerivedClosureFollowsLedger(kb):
    store, premiseA, _premiseB, derived = _seed(kb)

    closure = derivedClosure(store, [premiseA])

    assert derived in closure
    assert derivedClosure(store, [derived]) == set()


def testProveGoalCanExcludeDerivedFactAndStillUseRule(kb):
    store, _premA, _premB, derived = _seed(kb)

    baseline = proveGoal(store, "甲", "is_a", "乙")
    assert baseline["proved"] is True
    assert baseline["steps"][0]["kind"] == "fact", "未排除时应直接命中派生行"

    result = proveGoal(
        store, "甲", "is_a", "乙", exclusion=FactExclusion.of([derived])
    )

    assert result["proved"] is True
    assert result["steps"][0]["kind"] == "rule"
    assert result["steps"][0]["ref"] == "is_a_via_instance"


def testProveGoalFailsWhenPremisesAndDerivedAreExcluded(kb):
    store, premiseA, premiseB, derived = _seed(kb)

    result = proveGoal(
        store,
        "甲",
        "is_a",
        "乙",
        exclusion=FactExclusion.of([premiseA, premiseB, derived]),
    )

    assert result["proved"] is False
    assert result["steps"] == []
    assert result["missing"], "缺口必须如实报"


def testExplainGoalFallbackUsesProveGoalForRelayVariables(kb):
    """relay 规则中间变元（Z）的合一由 proveGoal 兜底，不把 Z 当字面量。"""
    store, _premA, _premB, derived = _seed(kb)

    result = explainGoal(
        store, "甲", "is_a", "乙", exclusion=FactExclusion.of([derived])
    )

    assert result["satisfied"] is True
    assert result["missing"] == []
    assert any(step.get("kind") == "rule" for step in result["steps"])


def testExplainGoalHonorsExclusion(kb):
    store, _premA, _premB, derived = _seed(kb)

    baseline = explainGoal(store, "甲", "is_a", "乙")
    baselineIds = [
        step.get("fact_id") for step in baseline["steps"] if step.get("kind") == "fact"
    ]
    assert derived in baselineIds, "未排除时解释树应能直接命中派生行"

    result = explainGoal(
        store, "甲", "is_a", "乙", exclusion=FactExclusion.of([derived])
    )

    factIds = [
        step.get("fact_id") for step in result["steps"] if step.get("kind") == "fact"
    ]
    assert derived not in factIds, "排除后不得从掩码事实直接解释"
