# -*- coding: utf-8 -*-
"""M5 live-verify：真事实库的采纳反馈上做每源校准影子诊断。

真 `KnowledgeFactStore` + 真 `recordAdoption`；category 作来源分组，confidence
作原始分。只报校准前后 ECE，不改融合层。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.fact_outcome import labelOf  # noqa: E402
from neurova.benchmark.source_calibration import (  # noqa: E402
    applySourceCalibration,
    autoCalibrationDecision,
    calibrationReport,
    fitSourceCalibration,
    rerankCandidates,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore  # noqa: E402

SEED = [
    ("crm-1", "crm", 0.9, "success"),
    ("crm-2", "crm", 0.9, "failure"),
    ("erp-1", "erp", 0.1, "success"),
    ("erp-2", "erp", 0.1, "success"),
]


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = KnowledgeFactStore(str(Path(tmp) / "calibration.db"))
        samples = []
        for key, category, confidence, outcome in SEED:
            subject = store.upsertSubject("default", key)
            factId = store.upsertFact(
                "default", subject, "calibration_predicate", key,
                f"事实 {key}", confidence=confidence, category=category,
            )
            store.recordAdoption(factId, outcome)
            row = store.fact(factId)
            samples.append(
                {
                    "source": row["category"],
                    "score": float(row["confidence"]),
                    "label": labelOf(row),
                }
            )

        model = fitSourceCalibration(samples, bins=5)
        report = calibrationReport(samples, model)
        print(f"model.globalRate={model['globalRate']}")
        print(f"report={report}")
        print(f"unknown@0.7={applySourceCalibration(model, 'new-source', 0.7)}")
        print(f"realDecision={autoCalibrationDecision(report)}")
        assert autoCalibrationDecision(report)["mode"] == "shadow"

        assert report["sources"]["crm"]["rawEce"] == 0.4
        assert report["sources"]["crm"]["calibratedEce"] == 0.0
        assert applySourceCalibration(model, "erp", 0.1) == 1.0
        assert applySourceCalibration(model, "new-source", 0.7) == 0.75

        # 模拟外部反馈：crm 过自信（0.9 只有 30% 成功），erp 欠自信（0.1 有 80%）。
        simulated = [
            {"source": "crm", "score": 0.9,
             "label": "success" if index < 30 else "failure"}
            for index in range(100)
        ] + [
            {"source": "erp", "score": 0.1,
             "label": "success" if index < 80 else "failure"}
            for index in range(100)
        ]
        simulatedModel = fitSourceCalibration(simulated, bins=10)
        simulatedReport = calibrationReport(simulated, simulatedModel)
        print(f"simulated report={simulatedReport}")
        print(f"simulatedDecision={autoCalibrationDecision(simulatedReport)}")
        ranked = rerankCandidates(
            simulatedModel,
            [
                {"id": "overconfident", "source": "crm", "score": 0.9},
                {"id": "underconfident", "source": "erp", "score": 0.1},
            ],
        )
        print(f"calibratedRanking={[item['id'] for item in ranked]}")
        assert ranked[0]["id"] == "underconfident"
        assert autoCalibrationDecision(simulatedReport)["mode"] == "on"
        assert simulatedReport["rawEce"] > 0.5
        assert simulatedReport["calibratedEce"] == 0.0
        print("PASS: M5 每源校准影子诊断（真库/真采纳反馈/校准前后 ECE）")
        store.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
