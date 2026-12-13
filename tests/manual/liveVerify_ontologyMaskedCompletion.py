# -*- coding: utf-8 -*-
"""O1 live-verify：真 ontology 临时库上的掩码补全基准。

真 SQLite 临时库 + 真 `productionAdmissionGate` + 真 `ForwardChainingEngine`
+ 真 `proveGoal`。掩码只走 `FactExclusion` 读侧排除，不删生产行、不改 status。

四个判据：
1. 可重建：掩掉一条实际使用的前提 + 其派生闭包，仍能经另一条规则路径证明；
2. 缺前提：两条路径的入口事实都掩掉，如实报缺；
3. 泄漏探针：只排前提、不排派生闭包时，证明直接命中派生行（leaked=True）——
   证明基准必须收集 `derivedClosure`；
4. 只读零写：掩码证明前后事实行数不变。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.ontology_completion import (  # noqa: E402
    derivedClosure,
    reliabilityOf,
    summarizeCompletion,
)
from neurova.knowledge.foundation.admission import (  # noqa: E402
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import (  # noqa: E402
    FactExclusion,
    KnowledgeFactStore,
)
from neurova.knowledge.ontology.backward_chaining import proveGoal  # noqa: E402
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine  # noqa: E402
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry  # noqa: E402

REACH = "reach"
PREDICATES = ("q", "r", "s", "t", REACH)
RULE_VIA_Q = [
    {"atom": "q", "subject": "X", "object": "Z"},
    {"atom": "r", "subject": "Z", "object": "Y"},
]
RULE_VIA_S = [
    {"atom": "s", "subject": "X", "object": "Z"},
    {"atom": "t", "subject": "Z", "object": "Y"},
]


def _admit(gate, subject, predicate, obj):
    content = f"{subject} {predicate} {obj}"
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
                    "actorId": "live-verify",
                    "mediumRef": "live:o1",
                    "statementText": content,
                }
            ],
        ),
        allowPendingSegments=True,
    ).factId


def _derivedAC(store, derivedIds):
    subjectA = store.resolveSubjectKey("default", "A")
    for factId in derivedIds:
        row = store.fact(factId)
        if (
            row
            and row.get("subject_key") == subjectA
            and row.get("predicate_term_id") == REACH
            and row.get("object_term") == "C"
        ):
            return factId
    raise AssertionError("前向链未推出 A reach C")


def _factRefs(result):
    refs = []

    def _walk(steps):
        for step in steps:
            if step.get("kind") == "fact":
                refs.append(step.get("ref") or step.get("fact_id"))
            _walk(step.get("sub") or [])

    _walk(result.get("steps") or [])
    return refs


def _prove(store, subject, obj, masked):
    closure = derivedClosure(store, masked)
    exclusion = FactExclusion.of(set(masked) | closure)
    result = proveGoal(store, subject, REACH, obj, exclusion=exclusion)
    refs = set(_factRefs(result))
    return result, closure, refs, bool(refs & (set(masked) | closure))


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = KnowledgeFactStore(str(Path(tmp) / "masked.db"))
        registry = OntologyTermRegistry(store)
        for predicate in PREDICATES:
            registry.register(predicate, "relation")
        gate = productionAdmissionGate(store)
        engine = ForwardChainingEngine(
            store, gateFactory=lambda st: productionAdmissionGate(st)
        )

        qab = _admit(gate, "A", "q", "B")
        _rbc = _admit(gate, "B", "r", "C")
        sad = _admit(gate, "A", "s", "D")
        _tdc = _admit(gate, "D", "t", "C")
        engine.registerRule(
            "reach_via_q", REACH, RULE_VIA_Q, materialization="enforce"
        )
        engine.registerRule(
            "reach_via_s", REACH, RULE_VIA_S, materialization="enforce"
        )
        derived = engine.fireAll(agentId="default")["derived"]
        derivedAC = _derivedAC(store, derived)
        premises = store._derivationLedger.premisesOf(derivedAC)
        assert premises, "派生行必须留下前提边"
        maskedPremise = premises[0]["premise_fact_id"]
        before = len(store.searchableFacts(agentId="default"))

        # 1) 可重建：掩掉实际用到的一条前提 + 派生闭包，另一条规则路径仍可证明。
        result, closure, refs, leaked = _prove(store, "A", "C", [maskedPremise])
        assert result["proved"] is True, "可重建 case 应证明成功"
        assert derivedAC in closure, "派生闭包必须包含 A reach C"
        assert not leaked, "排除派生闭包后不得泄漏"
        derivable = summarizeCompletion(
            [
                {
                    "expected": ["A reach C"],
                    "derived": ["A reach C"] if result["proved"] else [],
                    "missingPremise": not result["proved"],
                    "leaked": leaked,
                }
            ]
        )

        # 2) 缺前提：两条规则路径的入口事实都掩掉，如实报缺。
        resultMissing, _closure2, _refs2, leaked2 = _prove(
            store, "A", "C", [qab, sad]
        )
        assert resultMissing["proved"] is False, "缺前提 case 不应证明成功"
        assert resultMissing["missing"], "缺口必须如实列出"
        unrecoverable = summarizeCompletion(
            [
                {
                    "expected": ["A reach C"],
                    "derived": [],
                    "missingPremise": True,
                    "leaked": leaked2,
                }
            ]
        )

        # 3) 泄漏探针：只排前提、不排派生闭包，证明直接命中派生行。
        leakResult = proveGoal(
            store, "A", REACH, "C", exclusion=FactExclusion.of([maskedPremise])
        )
        leakRefs = set(_factRefs(leakResult))
        leakProbe = leakResult["proved"] is True and derivedAC in leakRefs
        assert leakProbe, "只排前提时派生行应可见（泄漏探针应为真）"

        # 4) 只读零写 + 重复一致性。
        after = len(store.searchableFacts(agentId="default"))
        assert after == before, "掩码证明不得写生产事实"
        runs = []
        for _ in range(3):
            repeat, _closure3, refs3, _leaked3 = _prove(store, "A", "C", [maskedPremise])
            assert repeat["proved"] is True
            runs.append(sorted(refs3))
        reliability = reliabilityOf(runs)

        print(f"derivable: {derivable}")
        print(f"unrecoverable: {unrecoverable}")
        print(f"leakProbe: leaked={leakProbe} derivedFact={derivedAC}")
        print(f"readOnly: facts {before} -> {after}; reliability={reliability}")
        assert derivable["exactRecall"] == 1.0, "可重建 case exactRecall 应为 1"
        assert derivable["leakRate"] == 0.0, "派生闭包排除后 leakRate 应为 0"
        assert unrecoverable["missingPremiseRate"] == 1.0, "缺前提必须如实报"
        assert reliability == 1.0, "重复运行应一致"
        print("PASS: O1 掩码补全 live-verify（真库/真咽喉/真前向链/只读零写）")
        store.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
