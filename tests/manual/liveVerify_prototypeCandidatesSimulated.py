# -*- coding: utf-8 -*-
"""O5 原型候选模拟观测：码本簇 → 待审批候选（不写本体）。

模拟标注只用于观察：四组向量、两组语义标签；`prototypeCandidates` 给
质心/支持数/纯度/建议标签，状态一律 pending。审批动作仅在本脚本内模拟，
不回写 ontology。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.discrete_codebook import (  # noqa: E402
    buildCodebook,
    prototypeCandidates,
)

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
    assert all(item["status"] == "pending" for item in candidates)
    assert all(item["support"] == 2 and item["purity"] == 1.0 for item in candidates)

    # 模拟审批：只把第一个候选标 approved；其余保持 pending，不写本体。
    approved = [dict(item) for item in candidates]
    approved[0]["status"] = "approved"
    print(f"simulatedApproval={[(item['suggestedLabel'], item['status']) for item in approved]}")
    assert approved[0]["status"] == "approved"
    assert approved[1]["status"] == "pending"
    print("PASS: O5 原型候选模拟观测（码本/纯度/待审批；零本体写入）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
