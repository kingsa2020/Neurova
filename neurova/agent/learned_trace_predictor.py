# -*- coding: utf-8 -*-
"""V6 P4 诊断：工具账本 → 逻辑回归 trace predictor（只读，不接门控）。

仅在历史样本足够时拟合，输出时间切分上的 AUC/Brier 与权重；不做 LLM、
不生成、不影响任何决策路径；sklearn 缺席或样本不足如实 `unevidenced`。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Sequence

FEATURE_NAMES = (
    "priorToolRate",
    "logToolCount",
    "recentFailureRate",
    "globalRate",
    "failureStreak",
)
MIN_SAMPLES = 12
TRAIN_RATIO = 0.7


def _brier(samples: Sequence[Mapping[str, Any]], scoreFn) -> float | None:
    if not samples:
        return None
    total = 0.0
    for sample in samples:
        probability = float(scoreFn(sample.get("features") or {}))
        actual = 1.0 if sample.get("label") == "success" else 0.0
        total += (probability - actual) ** 2
    return round(total / len(samples), 4)


def _buildSamples(history: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    ordered = sorted(
        history or [],
        key=lambda row: (
            float(row.get("created_at") or 0.0),
            str(row.get("tool_name") or ""),
        ),
    )
    perTool: Dict[str, List[bool]] = {}
    globalHistory: List[bool] = []
    samples: List[Dict[str, Any]] = []
    for row in ordered:
        status = str(row.get("status") or "").strip().lower()
        if status not in ("succeeded", "failed"):
            continue
        tool = str(row.get("tool_name") or "")
        prior = perTool.get(tool, [])
        count = len(prior)
        successes = sum(1 for value in prior if value)
        globalCount = len(globalHistory)
        globalSuccesses = sum(1 for value in globalHistory if value)
        recent = prior[-5:]
        recentFailures = (
            sum(1 for value in recent if not value) / len(recent)
            if recent else 0.0
        )
        streak = 0
        for value in reversed(prior):
            if value:
                break
            streak += 1
        features = {
            "priorToolRate": round((successes + 1) / (count + 2), 4),
            "logToolCount": round(math.log1p(count), 4),
            "recentFailureRate": round(recentFailures, 4),
            "globalRate": round(
                (globalSuccesses + 1) / (globalCount + 2), 4),
            "failureStreak": round(min(streak, 5) / 5.0, 4),
        }
        label = "success" if status == "succeeded" else "failure"
        samples.append({
            "label": label,
            "features": features,
            "baselineScore": features["priorToolRate"],
            "tool": tool,
        })
        success = status == "succeeded"
        perTool.setdefault(tool, []).append(success)
        globalHistory.append(success)
    return samples


def learnedTraceReport(
    history: Sequence[Mapping[str, Any]], *,
    minSamples: int = MIN_SAMPLES, trainRatio: float = TRAIN_RATIO,
) -> Dict[str, Any]:
    """时间切分逻辑回归报告；只读诊断，不接任何决策路径。"""
    samples = _buildSamples(history)
    if len(samples) < max(4, int(minSamples)):
        return {
            "state": "unevidenced",
            "reason": "insufficient_samples",
            "sampleCount": len(samples),
            "features": list(FEATURE_NAMES),
        }
    try:
        import numpy as np
        from sklearn.linear_model import LogisticRegression
    except Exception:  # noqa: BLE001 - sklearn/numpy 可选依赖
        return {
            "state": "unevidenced",
            "reason": "sklearn_unavailable",
            "sampleCount": len(samples),
            "features": list(FEATURE_NAMES),
        }
    split = int(len(samples) * min(0.9, max(0.5, float(trainRatio))))
    train, test = samples[:split], samples[split:]
    trainLabels = [1 if row["label"] == "success" else 0 for row in train]
    if len(set(trainLabels)) < 2 or not test:
        return {
            "state": "unevidenced",
            "reason": "single_class_train",
            "sampleCount": len(samples),
            "trainCount": len(train),
            "testCount": len(test),
            "features": list(FEATURE_NAMES),
        }
    matrix = np.asarray(
        [[row["features"][name] for name in FEATURE_NAMES] for row in train],
        dtype=float,
    )
    model = LogisticRegression(max_iter=500, solver="lbfgs")
    model.fit(matrix, trainLabels)
    testMatrix = np.asarray(
        [[row["features"][name] for name in FEATURE_NAMES] for row in test],
        dtype=float,
    )
    probabilities = model.predict_proba(testMatrix)[:, 1]

    predictorProbs = [
        {"label": row["label"], "features": {"score": float(prob)}}
        for row, prob in zip(test, probabilities)
    ]
    baselineSamples = [
        {"label": row["label"],
         "features": {"score": float(row["baselineScore"])}}
        for row in test
    ]
    from neurova.benchmark.fact_outcome import evaluateOutcomePrediction

    predictor = evaluateOutcomePrediction(
        predictorProbs, lambda features: features["score"])
    baseline = evaluateOutcomePrediction(
        baselineSamples, lambda features: features["score"])
    predictorBrier = _brier(
        predictorProbs, lambda features: features["score"])
    baselineBrier = _brier(
        baselineSamples, lambda features: features["score"])
    predictor.update({
        "brier": predictorBrier,
        "brier_state": "measured" if predictorBrier is not None else "unevidenced",
    })
    baseline.update({
        "brier": baselineBrier,
        "brier_state": "measured" if baselineBrier is not None else "unevidenced",
    })
    return {
        "state": "measured",
        "sampleCount": len(samples),
        "trainCount": len(train),
        "testCount": len(test),
        "features": list(FEATURE_NAMES),
        "coefficients": [round(float(value), 6) for value in model.coef_[0]],
        "intercept": round(float(model.intercept_[0]), 6),
        "predictor": predictor,
        "baseline": baseline,
    }


__all__ = ["FEATURE_NAMES", "MIN_SAMPLES", "learnedTraceReport"]
