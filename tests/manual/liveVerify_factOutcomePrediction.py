# -*- coding: utf-8 -*-
"""O3 live-verify：真 `KnowledgeFactStore` 上的采纳结果离线预测。

真 SQLite 临时库 + 真 `recordAdoption` + 真 `recordInjection`；按时间切分，
置信度基线算 AUC/AP，`unevidenced` 单列报缺失率。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.benchmark.fact_outcome import (  # noqa: E402
    evaluateOutcomeBySource,
    evaluateOutcomePrediction,
    extractFeatures,
    labelOf,
    reviewCandidates,
    timeSplit,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore  # noqa: E402

SEED = [
    ("s1", "0.90", "success", "2026-01-10T00:00:00+00:00"),
    ("s2", "0.80", "success", "2026-02-10T00:00:00+00:00"),
    ("s3", "0.70", "success", "2026-03-10T00:00:00+00:00"),
    ("f1", "0.20", "failure", "2026-04-10T00:00:00+00:00"),
    ("f2", "0.10", "failure", "2026-05-10T00:00:00+00:00"),
    ("u1", "0.50", "", "2026-06-10T00:00:00+00:00"),
]


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = KnowledgeFactStore(str(Path(tmp) / "outcome.db"))
        key = store.upsertSubject("default", "预测主体")
        rows = []
        for factId, confidence, outcome, recordedAt in SEED:
            factKey = store.upsertFact(
                "default", key, "outcome_predicate", factId,
                f"事实 {factId}", confidence=float(confidence),
                recordedAt=recordedAt,
            )
            store.recordInjection([factKey])
            if outcome:
                store.recordAdoption(factKey, outcome)
            rows.append(store.fact(factKey))

        train, test = timeSplit(rows, cutoff="2026-03-01")
        samples = [
            {"label": labelOf(row), "features": extractFeatures(row), "source": "seed"}
            for row in test
        ]
        report = evaluateOutcomePrediction(
            samples, lambda features: features["confidence"]
        )
        print(f"timeSplit: train={len(train)} test={len(test)}")
        print(f"labels: {[labelOf(row) for row in rows]}")
        print(f"report: {report}")
        print(f"bySource: {evaluateOutcomeBySource(samples, lambda features: features["confidence"])}")
        candidates = reviewCandidates(
            rows, lambda row: float(row.get("confidence") or 0.0)
        )
        print(
            "reviewCandidates: "
            f"{[(item['label'], item['score'], item['reasons']) for item in candidates]}"
        )

        assert len(train) == 2 and len(test) == 4
        assert report["missingLabelRate"] == 1 / 4
        assert report["auc"] == 1.0
        assert report["auc_state"] == "measured"
        assert report["averagePrecision"] == 1.0
        assert report["calibration_state"] == "measured"
        assert report["expectedCalibrationError"] is not None
        assert len(candidates) == 2
        assert all(item["reasons"] == ["adoption_failure"] for item in candidates)
        print("PASS: O3 结果接地离线预测（真库/真回写/时间切分/unevidenced 单列）")
        store.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
