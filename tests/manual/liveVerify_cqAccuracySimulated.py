# -*- coding: utf-8 -*-
"""O1 CQ 正确率：**模拟外部期望答案**下的真实引擎观测（多 CQ）。

模拟数据只用于观察管道：临时 ontology 库 + 真 engine/账本；期望答案由脚本
fixture 给出，不写生产 CQ 矩阵，不冒充产品正确率。

覆盖：
- CQ-03 传递闭包（A/B/C 三个主体）；
- CQ-02 A↔B 直接关系集合；
- CQ-05 推导结论的前提事实集合。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.cq_accuracy import evaluateCqAccuracy  # noqa: E402
from neurova.knowledge.foundation.admission import (  # noqa: E402
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore  # noqa: E402
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine  # noqa: E402
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry  # noqa: E402

SIMULATED_CLOSURE = {
    "A": {"B", "C", "D"},
    "B": {"C", "D"},
    "C": {"D"},
}
SIMULATED_DIRECT_RELATIONS = {"p", "q"}
TRANSITIVE = [
    {"atom": "p", "subject": "X", "object": "Z"},
    {"atom": "p", "subject": "Z", "object": "Y"},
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
                    "actorId": "simulated-cq",
                    "mediumRef": "sim:cq",
                    "statementText": content,
                }
            ],
        ),
        allowPendingSegments=True,
    ).factId


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = KnowledgeFactStore(str(Path(tmp) / "cq_acc.db"))
        registry = OntologyTermRegistry(store)
        for predicate in ("p", "q"):
            registry.register(predicate, "relation")
        gate = productionAdmissionGate(store)

        ab = _admit(gate, "A", "p", "B")
        _aqb = _admit(gate, "A", "q", "B")
        bc = _admit(gate, "B", "p", "C")
        cd = _admit(gate, "C", "p", "D")
        engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
        engine.registerRule(
            "p_transitive", "p", TRANSITIVE, materialization="enforce"
        )
        derived = engine.fireAll(agentId="default")["derived"]

        cases = []

        # CQ-03：传递闭包
        closureRows = engine.transitiveClosure("default", "p")
        actualClosure = {}
        for subjectKey, obj in closureRows:
            subject = (store.subjectFor(subjectKey) or {}).get("canonical_label") or ""
            actualClosure.setdefault(subject, set()).add(obj)
        for subject, expected in SIMULATED_CLOSURE.items():
            got = actualClosure.get(subject, set())
            cases.append(
                ("CQ-03", f"closure:{subject}", expected == got, sorted(got), sorted(expected))
            )

        # CQ-02：A↔B 直接关系集合（排除推导行）
        keyA = store.resolveSubjectKey("default", "A")
        actualRelations = {
            row["predicate_term_id"]
            for row in store.factsForSubject(keyA)
            if row["object_term"] == "B"
            and not (row.get("qualifier") or {}).get("derived_by")
        }
        cases.append(
            (
                "CQ-02",
                "relations:A-B",
                actualRelations == SIMULATED_DIRECT_RELATIONS,
                sorted(actualRelations),
                sorted(SIMULATED_DIRECT_RELATIONS),
            )
        )

        # CQ-05：A p C 的前提事实集合
        derivedFact = derived[0]
        actualPremises = {
            item["premise_fact_id"]
            for item in store._derivationLedger.premisesOf(derivedFact)
        }
        expectedPremises = {bc, cd}
        cases.append(
            (
                "CQ-05",
                "premises:B-D",
                actualPremises == expectedPremises,
                sorted(actualPremises),
                sorted(expectedPremises),
            )
        )

        measured = sum(1 for case in cases if case[2])
        for cqId, name, exact, actual, expected in cases:
            print(f"{cqId} {name} exact={exact} actual={actual} expected={expected}")
        accuracy = measured / len(cases)
        autoReport = evaluateCqAccuracy(store, engine)
        print(f"autoOracle={autoReport}")
        assert {item["cqId"] for item in autoReport} == {"CQ-02", "CQ-03", "CQ-05"}
        assert all(item["accuracyState"] == "measured" for item in autoReport)
        assert all(item["accuracy"] == 1.0 for item in autoReport)
        print(f"simulated accuracy={accuracy:.2f} accuracyState=measured "
              f"(cases={len(cases)})")
        assert accuracy == 1.0
        print("PASS: O1 CQ 正确率模拟观测（真 engine/真账本/期望仅 fixture）")
        store.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
