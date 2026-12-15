# -*- coding: utf-8 -*-
"""O3 结果接地：事实采纳结果预测的离线指标（先红后绿）。

纪律：`adoption_outcome` 是三态 success/failure/unevidenced；只有前两类进模型，
unevidenced 单列并报缺失率。本模块只算指标与特征，不写生产决策。
"""
from __future__ import annotations

from neurova.benchmark.fact_outcome import (
    calibrationBins,
    evaluateOutcomeBySource,
    evaluateOutcomePrediction,
    extractFeatures,
    labelOf,
    predictionReportFromFacts,
    reviewCandidates,
    timeSplit,
)


def _sample(label, confidence):
    return {"label": label, "features": {"confidence": confidence}}


def testCalibrationBinsTrackObservedRates():
    samples = [_sample("success", 0.9), _sample("failure", 0.1)]

    bins = calibrationBins(samples, lambda features: features["confidence"])

    occupied = {round(item["lower"], 1): item for item in bins if item["count"]}
    assert occupied[0.9]["positiveRate"] == 1.0
    assert occupied[0.1]["positiveRate"] == 0.0
    assert sum(item["count"] for item in bins) == 2


def testExpectedCalibrationErrorFlagsMiscalibration():
    samples = [_sample("success", 0.1)]

    report = evaluateOutcomePrediction(samples, lambda features: features["confidence"])

    assert report["expectedCalibrationError"] == 0.9
    assert report["calibration_state"] == "measured"


def testEvaluateBySourceGroupsReports():
    samples = [
        {**_sample("success", 0.9), "source": "crm"},
        {**_sample("failure", 0.2), "source": "crm"},
        {**_sample("success", 0.8), "source": "erp"},
    ]

    grouped = evaluateOutcomeBySource(
        samples, lambda features: features["confidence"]
    )

    assert grouped["crm"]["sampleCount"] == 2
    assert grouped["erp"]["sampleCount"] == 1
    assert grouped["crm"]["auc"] == 1.0


def testReviewCandidatesOnlyLowGroundingFacts():
    facts = [
        {"fact_id": "ok", "adoption_outcome": "success", "confidence": 0.9},
        {"fact_id": "bad", "adoption_outcome": "failure", "confidence": 0.2},
        {"fact_id": "blind", "adoption_outcome": "unevidenced", "confidence": 0.1},
        {"fact_id": "blindHigh", "adoption_outcome": "unevidenced", "confidence": 0.9},
        {"fact_id": "badHigh", "adoption_outcome": "failure", "confidence": 0.8},
    ]

    candidates = reviewCandidates(facts, lambda row: row["confidence"])

    assert [item["factId"] for item in candidates] == ["blind", "bad", "badHigh"]
    assert candidates[0]["reasons"] == ["unevidenced_low_score"]
    assert candidates[1]["reasons"] == ["adoption_failure"]


def testLabelOfThreeState():
    assert labelOf({"adoption_outcome": "success"}) == "success"
    assert labelOf({"adoption_outcome": "failure"}) == "failure"
    assert labelOf({"adoption_outcome": "unevidenced"}) == "unevidenced"
    assert labelOf({}) == "unevidenced"


def testEvaluateExcludesUnevidencedAndReportsMissingRate():
    samples = [
        _sample("success", 0.9),
        _sample("success", 0.8),
        _sample("failure", 0.2),
        _sample("failure", 0.1),
        _sample("unevidenced", 0.5),
    ]

    report = evaluateOutcomePrediction(samples, lambda features: features["confidence"])

    assert report["sampleCount"] == 4
    assert report["missingLabelRate"] == 0.2
    assert report["auc"] == 1.0
    assert report["auc_state"] == "measured"


def testInvertedScoresGiveZeroAuc():
    samples = [
        _sample("success", 0.1),
        _sample("failure", 0.9),
    ]

    report = evaluateOutcomePrediction(samples, lambda features: features["confidence"])

    assert report["auc"] == 0.0


def testSingleClassIsUnevidenced():
    samples = [_sample("success", 0.9), _sample("success", 0.8)]

    report = evaluateOutcomePrediction(samples, lambda features: features["confidence"])

    assert report["auc"] is None
    assert report["auc_state"] == "unevidenced"
    assert report["sampleCount"] == 2


def testTimeSplitIsChronological():
    rows = [
        {"fact_id": "c", "recorded_at": "2026-03-01"},
        {"fact_id": "a", "recorded_at": "2026-01-01"},
        {"fact_id": "b", "recorded_at": "2026-02-01"},
    ]

    train, test = timeSplit(rows, cutoff="2026-02-15")

    assert [row["fact_id"] for row in train] == ["a", "b"]
    assert [row["fact_id"] for row in test] == ["c"]


def testExtractFeaturesAvoidsOutcomeLeakage():
    features = extractFeatures(
        {
            "adoption_outcome": "success",
            "evidence_state": "evidenced",
            "confidence": 0.7,
            "assertion_count": 3,
            "injected_count": 2,
            "contradicted_by": ["x"],
            "recorded_at": "2026-12-01T00:00:00+00:00",
        },
        now="2026-12-11T00:00:00+00:00",
    )

    assert features["evidence"] == 1.0
    assert features["confidence"] == 0.7
    assert features["contradictions"] == 1.0
    assert features["recencyDays"] == 10.0
    assert "adoption_outcome" not in features


def testPredictionReportFromFactsExposesAucBySource():
    facts = [
        {"adoption_outcome": "success", "confidence": 0.9, "source": "erp"},
        {"adoption_outcome": "failure", "confidence": 0.1, "source": "erp"},
        {"adoption_outcome": "unevidenced", "confidence": 0.5, "source": "crm"},
    ]

    report = predictionReportFromFacts(facts)

    assert report["sampleCount"] == 3
    assert report["labelledCount"] == 2
    assert report["missingRate"] == 0.3333
    assert report["overall"]["auc"] == 1.0
    assert report["overall"]["auc_state"] == "measured"
    assert report["bySource"]["erp"]["auc"] == 1.0
    assert report["bySource"]["crm"]["auc_state"] == "unevidenced"
