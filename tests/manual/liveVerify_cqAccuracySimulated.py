# -*- coding: utf-8 -*-
"""O1 CQ 正确率：**模拟外部期望答案**下的真实引擎观测。

模拟数据只用于观察管道：临时 ontology 库 + 真 `ForwardChainingEngine.
transitiveClosure`；期望答案由脚本内 fixture 给出，不写生产 CQ 矩阵，
不冒充产品正确率。

CQ-03「从某实体出发沿传递关系能到哪些实体？」→ 三个主体各一条期望集合。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.knowledge.foundation.admission import (  # noqa: E402
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore  # noqa: E402
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine  # noqa: E402
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry  # noqa: E402

#: 模拟期望答案：从主体出发的可达客体集合（不含自反）。
SIMULATED_EXPECTED = {
    "A": {"B", "C", "D"},
    "B": {"C", "D"},
    "C": {"D"},
}


def _admit(gate, subject, obj):
    content = f"{subject} p {obj}"
    return gate.admit(
        AdmissionRequest(
            agentId="default",
            subjectLabel=subject,
            predicateTermId="p",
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
        registry.register("p", "relation")
        gate = productionAdmissionGate(store)
        for subject, obj in (("A", "B"), ("B", "C"), ("C", "D")):
            _admit(gate, subject, obj)

        engine = ForwardChainingEngine(store, gateFactory=productionAdmissionGate)
        rows = engine.transitiveClosure("default", "p")
        actual = {}
        for subjectKey, obj in rows:
            subject = (store.subjectFor(subjectKey) or {}).get("canonical_label") or ""
            actual.setdefault(subject, set()).add(obj)

        measured = 0
        for subject, expected in SIMULATED_EXPECTED.items():
            got = actual.get(subject, set())
            exact = got == expected
            measured += int(exact)
            print(f"CQ-03 subject={subject} expected={sorted(expected)} "
                  f"actual={sorted(got)} exact={exact}")

        accuracy = measured / len(SIMULATED_EXPECTED)
        print(f"simulated accuracy={accuracy:.2f} accuracyState=measured "
              f"(cases={len(SIMULATED_EXPECTED)})")
        assert accuracy == 1.0
        assert accuracy is not None and 0.0 <= accuracy <= 1.0
        print("PASS: O1 CQ 正确率模拟观测（真 engine/临时库/期望答案仅 fixture）")
        store.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
