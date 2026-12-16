# -*- coding: utf-8 -*-
"""O3 结果接地：事实采纳结果（success/failure）的离线预测指标。

只做离线评测：不写生产决策、不自动退休事实。`unevidenced`（没测过）单列，
不进 AUC/PR 分母，并单独报缺失率——把“没测过”折成负类会污染结论。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

SUCCESS = "success"
FAILURE = "failure"
UNEVIDENCED = "unevidenced"


def _parseInstant(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        logger.debug("时间戳解析失败，按缺失处理: %r (%s)", text, exc)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def labelOf(fact: Mapping[str, Any]) -> str:
    """三态标签：success/failure/unevidenced（缺省与未知一律 unevidenced）。"""
    value = str(
        fact.get("adoption_outcome")
        or fact.get("latest_adoption_outcome")
        or ""
    ).strip().lower()
    return value if value in (SUCCESS, FAILURE) else UNEVIDENCED


def extractFeatures(fact: Mapping[str, Any], *, now: Any = None) -> Dict[str, float]:
    """抽取预测特征；**不读** adoption_outcome，避免标签泄漏。"""
    current = _parseInstant(now) or datetime.now(timezone.utc)
    recorded = _parseInstant(fact.get("recorded_at"))
    recencyDays = 0.0
    if recorded is not None:
        recencyDays = max(0.0, (current - recorded).total_seconds() / 86400.0)
    return {
        "evidence": 1.0 if str(fact.get("evidence_state") or "") == "evidenced" else 0.0,
        "confidence": float(fact.get("confidence") or 0.0),
        "assertions": min(float(fact.get("assertion_count") or 0), 10.0) / 10.0,
        "injected": min(float(fact.get("injected_count") or 0), 10.0) / 10.0,
        "contradictions": float(len(fact.get("contradicted_by") or [])),
        "recencyDays": round(recencyDays, 4),
    }


def _auc(positives: Sequence[float], negatives: Sequence[float]) -> Optional[float]:
    if not positives or not negatives:
        return None
    wins = 0.0
    for positive in positives:
        for negative in negatives:
            if positive > negative:
                wins += 1.0
            elif positive == negative:
                wins += 0.5
    return round(wins / (len(positives) * len(negatives)), 4)


def _averagePrecision(scored: Sequence[Tuple[float, str]]) -> Optional[float]:
    ordered = sorted(scored, key=lambda pair: (-pair[0], pair[1]))
    hits = 0
    precisions: List[float] = []
    for index, (_score, label) in enumerate(ordered, start=1):
        if label == SUCCESS:
            hits += 1
            precisions.append(hits / index)
    return round(sum(precisions) / len(precisions), 4) if precisions else None


def calibrationBins(
    samples: Sequence[Mapping[str, Any]],
    scoreFn: Callable[[Mapping[str, float]], float],
    *,
    bins: int = 10,
) -> List[Dict[str, Any]]:
    """按分数分桶的校准曲线；只收 success/failure，空桶也返回（曲线连续）。"""
    count = max(1, int(bins))
    buckets = [
        {"lower": index / count, "upper": (index + 1) / count,
         "count": 0, "scoreSum": 0.0, "positive": 0}
        for index in range(count)
    ]
    for sample in samples:
        label = str(sample.get("label") or "").lower()
        if label not in (SUCCESS, FAILURE):
            continue
        score = min(1.0, max(0.0, float(scoreFn(sample.get("features") or {}))))
        index = min(count - 1, int(score * count))
        bucket = buckets[index]
        bucket["count"] += 1
        bucket["scoreSum"] += score
        bucket["positive"] += int(label == SUCCESS)
    return [
        {
            "lower": round(bucket["lower"], 4),
            "upper": round(bucket["upper"], 4),
            "count": bucket["count"],
            "meanScore": (
                round(bucket["scoreSum"] / bucket["count"], 4)
                if bucket["count"] else None
            ),
            "positiveRate": (
                round(bucket["positive"] / bucket["count"], 4)
                if bucket["count"] else None
            ),
        }
        for bucket in buckets
    ]


def _expectedCalibrationError(bins: Sequence[Mapping[str, Any]]) -> Optional[float]:
    total = sum(int(bucket["count"]) for bucket in bins)
    if not total:
        return None
    error = 0.0
    for bucket in bins:
        count = int(bucket["count"])
        if not count:
            continue
        error += (count / total) * abs(
            float(bucket["positiveRate"]) - float(bucket["meanScore"])
        )
    return round(error, 4)


def evaluateOutcomePrediction(
    samples: Sequence[Mapping[str, Any]],
    scoreFn: Callable[[Mapping[str, float]], float],
) -> Dict[str, Any]:
    """过滤 unevidenced 后算 AUC/AP；单类或无标签时如实标 unevidenced。"""
    total = len(samples)
    labelled = [
        sample for sample in samples
        if str(sample.get("label") or "").lower() in (SUCCESS, FAILURE)
    ]
    missing = total - len(labelled)
    positives = [
        float(scoreFn(sample.get("features") or {}))
        for sample in labelled
        if str(sample.get("label")).lower() == SUCCESS
    ]
    negatives = [
        float(scoreFn(sample.get("features") or {}))
        for sample in labelled
        if str(sample.get("label")).lower() == FAILURE
    ]
    auc = _auc(positives, negatives)
    scored = [
        (float(scoreFn(sample.get("features") or {})), str(sample.get("label")).lower())
        for sample in labelled
    ]
    bins = calibrationBins(samples, scoreFn)
    calibrationError = _expectedCalibrationError(bins)
    return {
        "sampleCount": len(labelled),
        "missingLabelRate": round(missing / total, 4) if total else 0.0,
        "positiveRate": (
            round(len(positives) / len(labelled), 4) if labelled else 0.0
        ),
        "auc": auc,
        "auc_state": "measured" if auc is not None else UNEVIDENCED,
        "averagePrecision": _averagePrecision(scored) if labelled else None,
        "calibration": bins,
        "expectedCalibrationError": calibrationError,
        "calibration_state": (
            "measured" if calibrationError is not None else UNEVIDENCED
        ),
    }


def evaluateOutcomeBySource(
    samples: Sequence[Mapping[str, Any]],
    scoreFn: Callable[[Mapping[str, float]], float],
) -> Dict[str, Dict[str, Any]]:
    """按 `sample["source"]` 分组，各组独立算同一套指标。"""
    grouped: Dict[str, List[Mapping[str, Any]]] = {}
    for sample in samples:
        source = str(sample.get("source") or "unknown")
        grouped.setdefault(source, []).append(sample)
    return {
        source: evaluateOutcomePrediction(rows, scoreFn)
        for source, rows in grouped.items()
    }


def reviewCandidates(
    facts: Sequence[Mapping[str, Any]],
    scoreFn: Callable[[Mapping[str, Any]], float],
    *,
    threshold: float = 0.5,
) -> List[Dict[str, Any]]:
    """低接地事实的人工复核候选（只读；不自动删/退休）。

    - `failure`：实际采纳失败，全部进候选；
    - `unevidenced` 且预测成功率 < threshold：没测过又低分，进候选；
    - `success` 与高分 `unevidenced` 不进。
    """
    candidates: List[Dict[str, Any]] = []
    for fact in facts:
        label = labelOf(fact)
        score = float(scoreFn(fact))
        reasons: List[str] = []
        if label == FAILURE:
            reasons.append("adoption_failure")
        elif label == UNEVIDENCED and score < float(threshold):
            reasons.append("unevidenced_low_score")
        if reasons:
            candidates.append(
                {
                    "factId": str(fact.get("fact_id") or ""),
                    "label": label,
                    "score": round(score, 4),
                    "reasons": reasons,
                }
            )
    return sorted(candidates, key=lambda item: (item["score"], item["factId"]))


def outcomeSamplesFromFacts(facts: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """事实行 → 预测评测样本：label 三态 + 特征 + 来源（只读投影）。"""
    samples: List[Dict[str, Any]] = []
    for fact in facts or []:
        samples.append({
            "label": labelOf(fact),
            "features": extractFeatures(fact),
            "source": str(fact.get("source") or "unknown"),
        })
    return samples


def predictionReportFromFacts(
    facts: Sequence[Mapping[str, Any]],
    *,
    scoreFn: Optional[Callable[[Mapping[str, float]], float]] = None,
) -> Dict[str, Any]:
    """生产只读预测评测：AUC/AP/ECE + 按源分组；无标签一律 unevidenced。"""
    samples = outcomeSamplesFromFacts(facts)
    scorer = scoreFn or (lambda features: float(features.get("confidence") or 0.0))
    labelled = sum(1 for sample in samples
                   if sample["label"] in (SUCCESS, FAILURE))
    return {
        "sampleCount": len(samples),
        "labelledCount": labelled,
        "missingRate": round(1.0 - labelled / len(samples), 4) if samples else None,
        "overall": evaluateOutcomePrediction(samples, scorer),
        "bySource": evaluateOutcomeBySource(samples, scorer),
    }


def timeSplit(
    rows: Sequence[Mapping[str, Any]], *, cutoff: str
) -> Tuple[List[Mapping[str, Any]], List[Mapping[str, Any]]]:
    """按 `recorded_at` 字符串切分；缺时间的行进训练集（不把未知判成未来）。"""
    boundary = str(cutoff or "")
    train = [
        row for row in rows
        if not str(row.get("recorded_at") or "") or str(row.get("recorded_at")) < boundary
    ]
    test = [
        row for row in rows
        if str(row.get("recorded_at") or "") and str(row.get("recorded_at")) >= boundary
    ]
    return train, test
