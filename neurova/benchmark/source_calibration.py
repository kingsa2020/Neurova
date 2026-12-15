# -*- coding: utf-8 -*-
"""M5 每源校准：分桶影子诊断 + 运行时融合权重来源。

- 诊断面：按来源拟合分桶经验成功率，报告校准前后 ECE，不改各源分数；
- 运行时面：`fusionWeightsFromSamples` 只吃 success/failure 样本，给出每源
  `成功率 / 全局成功率` 的融合权重；unevidenced 不进分母，样本不足保持 1.0。

标签纪律同 O3：success/failure 进拟合，unevidenced 单列报缺失率。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Sequence

SUCCESS = "success"
FAILURE = "failure"


def _binIndex(score: float, bins: int) -> int:
    return min(bins - 1, int(score * bins))


def _bucketize(
    samples: Sequence[Mapping[str, Any]], bins: int
) -> List[Dict[str, int]]:
    buckets = [{"count": 0, "positive": 0} for _ in range(bins)]
    for sample in samples:
        score = min(1.0, max(0.0, float(sample.get("score") or 0.0)))
        bucket = buckets[_binIndex(score, bins)]
        bucket["count"] += 1
        bucket["positive"] += int(str(sample.get("label")) == SUCCESS)
    return buckets


def fitSourceCalibration(
    samples: Sequence[Mapping[str, Any]], *, bins: int = 5
) -> Dict[str, Any]:
    """按 source 拟合分桶经验成功率；无标签样本不进拟合。"""
    count = max(1, int(bins))
    labelled = [
        sample for sample in samples
        if str(sample.get("label") or "").lower() in (SUCCESS, FAILURE)
    ]
    perSource: Dict[str, List[Mapping[str, Any]]] = {}
    for sample in labelled:
        perSource.setdefault(str(sample.get("source") or "unknown"), []).append(sample)
    sources: Dict[str, Any] = {}
    for source, rows in perSource.items():
        buckets = _bucketize(rows, count)
        sources[source] = {
            "sampleCount": len(rows),
            "rate": round(
                sum(bucket["positive"] for bucket in buckets) / len(rows), 4
            ),
            "bins": [
                {
                    "lower": round(index / count, 4),
                    "upper": round((index + 1) / count, 4),
                    "count": bucket["count"],
                    "rate": (
                        round(bucket["positive"] / bucket["count"], 4)
                        if bucket["count"] else None
                    ),
                }
                for index, bucket in enumerate(buckets)
            ],
        }
    total = len(labelled)
    globalRate = (
        round(sum(int(str(s.get("label")) == SUCCESS) for s in labelled) / total, 4)
        if total else 0.0
    )
    return {
        "bins": count,
        "globalRate": globalRate,
        "sources": sources,
    }


def applySourceCalibration(
    model: Mapping[str, Any], source: str, score: float
) -> float:
    """把原始分映射到该源该桶的历史成功率；未知源回落全局率。"""
    clamped = min(1.0, max(0.0, float(score)))
    entry = (model.get("sources") or {}).get(str(source or "unknown"))
    if not entry:
        return float(model.get("globalRate") or 0.0)
    count = int(model.get("bins") or 5)
    bucket = entry["bins"][_binIndex(clamped, count)]
    if bucket.get("count"):
        return float(bucket["rate"])
    return float(entry.get("rate") or model.get("globalRate") or 0.0)


#: M5 接融合层：同源 measured 样本达到该数后才启用每源权重。
MIN_FUSION_WEIGHT_SAMPLES = 20
#: 权重收口：不让偏差源被整段剔除，也不让高成功率源压死其他源。
MIN_FUSION_WEIGHT = 0.25
MAX_FUSION_WEIGHT = 2.0


def fusionWeightsFromSamples(
    samples: Sequence[Mapping[str, Any]],
    *,
    sources: Sequence[str] | None = None,
    minSamples: int = MIN_FUSION_WEIGHT_SAMPLES,
    minWeight: float = MIN_FUSION_WEIGHT,
    maxWeight: float = MAX_FUSION_WEIGHT,
) -> Dict[str, float]:
    """每源融合权重 = 该源成功率 / 全局成功率；只吃 success/failure。

    - `unevidenced` 不进 `fitSourceCalibration` 的分子分母，因此"没测过"不会被
      折成低分，也不会把已测源的平均成功率拉偏；
    - 同源 measured 样本不足 `minSamples`、或全局成功率为 0（比值无意义）时
      权重保持 1.0，即默认行为不变；
    - 返回键统一小写，供 M1 融合按路由/行来源查表；`sources` 不传时只返回
      出现过的 measured 源。
    """
    model = fitSourceCalibration(samples)
    measured = {
        str(source).strip().lower(): entry
        for source, entry in (model.get("sources") or {}).items()
    }
    names = list(measured) if sources is None else [
        str(source or "unknown").strip().lower() for source in sources
    ]
    globalRate = float(model.get("globalRate") or 0.0)
    weights: Dict[str, float] = {}
    for name in names:
        entry = measured.get(name)
        if (
            not entry
            or globalRate <= 0.0
            or int(entry.get("sampleCount") or 0) < int(minSamples)
        ):
            weights[name] = 1.0
            continue
        raw = float(entry.get("rate") or 0.0) / globalRate
        weights[name] = round(
            min(float(maxWeight), max(float(minWeight), raw)), 4
        )
    return weights


def _expectedCalibrationError(
    samples: Sequence[Mapping[str, Any]],
    scoreFn: Callable[[Mapping[str, Any]], float],
    *,
    bins: int = 10,
) -> float | None:
    labelled = [
        sample for sample in samples
        if str(sample.get("label") or "").lower() in (SUCCESS, FAILURE)
    ]
    if not labelled:
        return None
    buckets = [{"count": 0, "scoreSum": 0.0, "positive": 0} for _ in range(bins)]
    for sample in labelled:
        score = min(1.0, max(0.0, float(scoreFn(sample))))
        bucket = buckets[_binIndex(score, bins)]
        bucket["count"] += 1
        bucket["scoreSum"] += score
        bucket["positive"] += int(str(sample.get("label")) == SUCCESS)
    total = len(labelled)
    error = 0.0
    for bucket in buckets:
        if not bucket["count"]:
            continue
        meanScore = bucket["scoreSum"] / bucket["count"]
        positiveRate = bucket["positive"] / bucket["count"]
        error += (bucket["count"] / total) * abs(positiveRate - meanScore)
    return round(error, 4)


def samplesFromFacts(
    facts: Sequence[Mapping[str, Any]]
) -> List[Dict[str, Any]]:
    """事实行 → 校准样本：来源优先取 `source`，其次 `_source_profile.sourceType`。

    `confidence` 作原始分；标签只认 success/failure，其余一律 unevidenced。
    只做只读投影，不改事实、不改融合。
    """
    samples: List[Dict[str, Any]] = []
    for fact in facts:
        qualifier = fact.get("qualifier")
        profile = (
            qualifier.get("_source_profile")
            if isinstance(qualifier, Mapping) else None
        )
        source = str(
            fact.get("source")
            or (profile.get("sourceType") if isinstance(profile, Mapping) else "")
            or "unknown"
        )
        label = str(
            fact.get("adoption_outcome")
            or fact.get("latest_adoption_outcome")
            or ""
        ).lower()
        if label not in (SUCCESS, FAILURE):
            label = "unevidenced"
        samples.append({
            "source": source,
            "score": min(1.0, max(0.0, float(fact.get("confidence") or 0.0))),
            "label": label,
        })
    return samples


def calibrationReport(
    samples: Sequence[Mapping[str, Any]], model: Mapping[str, Any]
) -> Dict[str, Any]:
    """校准前后 ECE 对照；unevidenced 单列报缺失率。"""
    total = len(samples)
    labelled = [
        sample for sample in samples
        if str(sample.get("label") or "").lower() in (SUCCESS, FAILURE)
    ]
    perSource: Dict[str, List[Mapping[str, Any]]] = {}
    for sample in labelled:
        perSource.setdefault(str(sample.get("source") or "unknown"), []).append(sample)
    sources: Dict[str, Any] = {}
    for source, rows in perSource.items():
        raw = _expectedCalibrationError(rows, lambda sample: sample.get("score"))
        calibrated = _expectedCalibrationError(
            rows,
            lambda sample, source=source: applySourceCalibration(
                model, source, sample.get("score")
            ),
        )
        sources[source] = {
            "sampleCount": len(rows),
            "rawEce": raw,
            "calibratedEce": calibrated,
        }
    return {
        "sources": sources,
        "sampleCount": sum(item["sampleCount"] for item in sources.values()),
        "missingLabelRate": (
            round((total - len(labelled)) / total, 4) if total else 0.0
        ),
        "rawEce": _expectedCalibrationError(labelled, lambda s: s.get("score")),
        "calibratedEce": _expectedCalibrationError(
            labelled,
            lambda s: applySourceCalibration(
                model, str(s.get("source") or "unknown"), s.get("score")
            ),
        ),
    }


def rerankCandidates(
    model: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    *,
    sourceKey: str = "source",
    scoreKey: str = "score",
) -> List[Dict[str, Any]]:
    """按校准后成功率重排候选；只用于离线/影子观测，不改生产融合。"""
    ranked = [dict(candidate) for candidate in candidates]
    ranked.sort(
        key=lambda candidate: (
            -applySourceCalibration(
                model,
                str(candidate.get(sourceKey) or "unknown"),
                float(candidate.get(scoreKey) or 0.0),
            ),
            str(candidate.get("id") or ""),
        )
    )
    return ranked


def autoCalibrationDecision(
    report: Mapping[str, Any],
    *,
    minSamples: int = 100,
    maxEce: float = 0.05,
) -> Dict[str, Any]:
    """按样本量与校准后 ECE 自动决定 shadow→on；不达标保持 shadow。"""
    sampleCount = int(
        report.get("sampleCount")
        or sum(
            int(item.get("sampleCount") or 0)
            for item in (report.get("sources") or {}).values()
        )
    )
    calibrated = report.get("calibratedEce")
    if sampleCount < int(minSamples):
        return {
            "mode": "shadow", "sampleCount": sampleCount,
            "basis": "样本不足：%s < %s" % (sampleCount, minSamples),
        }
    if calibrated is None or float(calibrated) > float(maxEce):
        return {
            "mode": "shadow", "sampleCount": sampleCount,
            "basis": "校准 ECE 未达阈值：%s > %s" % (calibrated, maxEce),
        }
    return {
        "mode": "on", "sampleCount": sampleCount,
        "basis": "样本 %s ≥ %s 且校准 ECE %s ≤ %s"
                 % (sampleCount, minSamples, calibrated, maxEce),
    }
