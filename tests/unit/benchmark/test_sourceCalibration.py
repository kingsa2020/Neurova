# -*- coding: utf-8 -*-
"""M5 每源校准影子诊断：按来源拟合分桶经验成功率，比较校准前后 ECE。"""
from __future__ import annotations

from neurova.benchmark.source_calibration import (
    applySourceCalibration,
    calibrationReport,
    fitSourceCalibration,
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


def testReportKeepsUnevidencedOutOfDenominator():
    samples = _samples("crm", 0.9, ["success", "unevidenced"])

    report = calibrationReport(samples, fitSourceCalibration(samples, bins=5))

    assert report["sources"]["crm"]["sampleCount"] == 1
    assert report["missingLabelRate"] == 0.5
