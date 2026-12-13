# -*- coding: utf-8 -*-
"""O5 原型候选模拟观测：码本簇 → 待审批候选（不写本体）。

模拟标注只用于观察：四组向量、两组语义标签；`prototypeCandidates` 给
质心/支持数/纯度/建议标签，状态一律 pending。审批动作仅在本脚本内模拟，
不回写 ontology。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.discrete_codebook import (  # noqa: E402
    buildCodebook,
    prototypeCandidates,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore  # noqa: E402
from neurova.knowledge.ontology.prototype_approval import approvePrototype  # noqa: E402
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry  # noqa: E402

VECTORS = [
    [0.0, 0.0], [0.1, 0.0],
    [10.0, 10.0], [10.1, 10.0],
]
LABELS = ["Order", "Order", "Invoice", "Invoice"]


def main() -> int:
    model = buildCodebook(VECTORS, k=2)
    candidates = prototypeCandidates(model, VECTORS, LABELS)
    print(f"candidates={candidates}")

    assert len(candidates) == 2
    assert {item["suggestedLabel"] for item in candidates} == {"Order", "Invoice"}
    assert all(item["status"] == "auto_promoted" for item in candidates)
    assert all(item["support"] == 2 and item["purity"] == 1.0 for item in candidates)

    # 高纯度/足支持已自动晋升；人工只需复核低纯度/低支持项（本例 0 条）。
    humanReview = [item for item in candidates if item["status"] == "pending"]
    print(f"autoPromoted={len(candidates)} humanReview={len(humanReview)}")
    assert humanReview == []

    # 显式审批才写本体：只注册第一个候选，第二个保持未落笔。
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = KnowledgeFactStore(str(Path(tmp) / "prototype.db"))
        registry = OntologyTermRegistry(store)
        receipt = approvePrototype(registry, candidates[0], approvedBy="simulated-calibrator")
        print(f"approval={receipt}")
        assert receipt["status"] == "approved"
        assert registry.term("Order")["kind"] == "concept"
        assert registry.term("Invoice") is None
        store.close()
    print("PASS: O5 原型候选模拟观测（码本/纯度/自动晋升/显式审批；仅审批写本体）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
