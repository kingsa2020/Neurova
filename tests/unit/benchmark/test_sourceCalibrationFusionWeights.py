# -*- coding: utf-8 -*-
"""U5 M5：每源校准权重只吃 measured 样本，unevidenced 不参与降权。"""
from __future__ import annotations

from neurova.benchmark.source_calibration import fusionWeightsFromSamples


def _sample(source: str, label: str, score: float = 0.8) -> dict:
    return {"source": source, "score": score, "label": label}


def testNoMeasuredSamplesKeepEverySourceAtOne():
    samples = [_sample("crm", "unevidenced") for _ in range(20)]

    weights = fusionWeightsFromSamples(samples, sources=["crm", "erp"])

    assert weights == {"crm": 1.0, "erp": 1.0}


def testMeasuredBiasProducesPerSourceWeight():
    samples = (
        [_sample("crm", "success") for _ in range(20)]
        + [_sample("erp", "failure") for _ in range(20)]
    )

    weights = fusionWeightsFromSamples(samples, sources=["crm", "erp"])

    # 全局成功率 0.5：crm 1 / 0.5、erp 0 / 0.5，两侧按 clamp 收口。
    assert weights["crm"] == 2.0
    assert weights["erp"] == 0.25


def testUnevidencedDoesNotMoveMeasuredSourceWeight():
    measured = (
        [_sample("crm", "success") for _ in range(10)]
        + [_sample("crm", "failure") for _ in range(10)]
    )
    noisy = measured + [_sample("crm", "unevidenced") for _ in range(100)]

    assert fusionWeightsFromSamples(measured, sources=["crm"])["crm"] == 1.0
    assert fusionWeightsFromSamples(noisy, sources=["crm"])["crm"] == 1.0
    assert fusionWeightsFromSamples(
        [_sample("erp", "unevidenced") for _ in range(20)], sources=["erp"]
    )["erp"] == 1.0


def testInsufficientMeasuredSamplesStayAtOne():
    samples = (
        [_sample("crm", "success") for _ in range(5)]
        + [_sample("erp", "failure") for _ in range(20)]
    )

    weights = fusionWeightsFromSamples(samples, sources=["crm", "erp"])

    assert weights["crm"] == 1.0
    assert weights["erp"] == 0.25
