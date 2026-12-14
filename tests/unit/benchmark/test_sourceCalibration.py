# -*- coding: utf-8 -*-
"""M5 每源校准影子诊断：按来源拟合分桶经验成功率，比较校准前后 ECE。"""
from __future__ import annotations

from neurova.benchmark.source_calibration import (
    applySourceCalibration,
    autoCalibrationDecision,
    calibrationReport,
    fitSourceCalibration,
    rerankCandidates,
)


def _samples(source, score, labels):
    return [
        {"source": source, "score": score, "label": label}
        for label in labels
    ]


def testOverconfidentSourceIsCalibratedDown():
    samples = _samples("crm", 0.9, ["success", "failure"])

    model = fitSourceCalibration(samples, bins=5)
    report = calibrationReport(samples, model)

    assert applySourceCalibration(model, "crm", 0.9) == 0.5
    assert report["sources"]["crm"]["rawEce"] == 0.4
    assert report["sources"]["crm"]["calibratedEce"] == 0.0


def testUnderconfidentSourceIsCalibratedUp():
    samples = _samples("erp", 0.1, ["success", "success"])

    model = fitSourceCalibration(samples, bins=5)

    assert applySourceCalibration(model, "erp", 0.1) == 1.0


def testUnknownSourceFallsBackToGlobalRate():
    samples = (
        _samples("crm", 0.9, ["success", "failure"])
        + _samples("erp", 0.1, ["success", "success"])
    )

    model = fitSourceCalibration(samples, bins=5)

    assert applySourceCalibration(model, "new-source", 0.7) == 0.75


def testRerankUsesCalibratedRates():
    samples = (
        _samples("crm", 0.9, ["failure"] * 5)
        + _samples("erp", 0.1, ["success"] * 5)
    )
    model = fitSourceCalibration(samples, bins=5)

    ranked = rerankCandidates(
        model,
        [
            {"id": "overconfident", "source": "crm", "score": 0.9},
            {"id": "underconfident", "source": "erp", "score": 0.1},
        ],
    )

    assert [item["id"] for item in ranked] == ["underconfident", "overconfident"]


def testAutoDecisionEnablesWithEnoughSamples():
    samples = _samples("crm", 0.9, ["success"] * 50 + ["failure"] * 50)
    report = calibrationReport(samples, fitSourceCalibration(samples, bins=10))

    decision = autoCalibrationDecision(report, minSamples=100, maxEce=0.05)

    assert decision["mode"] == "on"
    assert decision["sampleCount"] == 100


def testAutoDecisionKeepsShadowWhenSparse():
    samples = _samples("crm", 0.9, ["success", "failure"])
    report = calibrationReport(samples, fitSourceCalibration(samples, bins=5))

    decision = autoCalibrationDecision(report, minSamples=100, maxEce=0.05)

    assert decision["mode"] == "shadow"
    assert "样本" in decision["basis"]


def testReportKeepsUnevidencedOutOfDenominator():
    samples = _samples("crm", 0.9, ["success", "unevidenced"])

    report = calibrationReport(samples, fitSourceCalibration(samples, bins=5))

    assert report["sources"]["crm"]["sampleCount"] == 1
    assert report["missingLabelRate"] == 0.5


def testSamplesFromFactsReadsSourceProfileAndAdoptionLabel():
    from neurova.benchmark.source_calibration import samplesFromFacts

    facts = [
        {
            "adoption_outcome": "success",
            "confidence": 0.9,
            "qualifier": {"_source_profile": {"sourceType": "crm"}},
        },
        {
            "adoption_outcome": "failure",
            "confidence": 0.2,
            "source": "erp",
        },
        {
            "adoption_outcome": None,
            "confidence": 0.5,
        },
    ]

    samples = samplesFromFacts(facts)

    assert samples == [
        {"source": "crm", "score": 0.9, "label": "success"},
        {"source": "erp", "score": 0.2, "label": "failure"},
        {"source": "unknown", "score": 0.5, "label": "unevidenced"},
    ]
