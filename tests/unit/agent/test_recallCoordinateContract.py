# -*- coding: utf-8 -*-
"""M1 共享坐标：跨 kind 不比较 raw score，校准分统一到 0..1。"""
from __future__ import annotations

from neurova.agent.memory_retrieval_chain import RetrievalQuality, RetrievalResult
from neurova.agent.recall_coordinate import (
    calibrateRows,
    fuseRecallSources,
    recallCoordinates,
)
from neurova.cognitive_layers.memory_layer.unified_retriever import UnifiedRetriever


def _result(source, rows):
    return RetrievalResult(
        memories=rows, source=source, quality=0.5,
        quality_level=RetrievalQuality.FAIR, retrieval_time=0.0,
    )


def testRecallCoordinatesExposeKindRankAndCalibration():
    coords = recallCoordinates([
        _result("MoERetriever", [{"id": "m1", "score": 0.9}, {"id": "m2", "score": 0.8}]),
        _result("KnowledgeRetriever", [{"id": "k1", "score": 0.7}]),
    ])

    byId = {row["id"]: row for row in coords}
    assert byId["m1"]["scoreKind"] == "activation"
    assert byId["k1"]["scoreKind"] == "relevance"
    assert byId["m1"]["calibratedScore"] == 1.0
    assert byId["m2"]["calibratedScore"] == 0.5
    assert byId["k1"]["calibratedScore"] == 1.0
    assert byId["m1"]["trust"] == 0.5


def testCalibrateRowsDoesNotCompareTemperatureToRelevanceRaw():
    rows = [
        {"id": "hot", "score": 90, "source": "unified", "scoreKind": "temperature"},
        {"id": "rel", "score": 0.9, "source": "knowledge", "scoreKind": "relevance"},
        {"id": "cold", "score": 10, "source": "unified", "scoreKind": "temperature"},
    ]

    out = calibrateRows(
        rows,
        sourceOf=lambda row: row.get("source", ""),
        scoreOf=lambda row: row.get("score", 0),
        kindOf=lambda row: row.get("scoreKind", "relevance"),
    )

    assert [row["id"] for row in out][:2] == ["hot", "rel"]
    assert all(0.0 <= row["calibratedScore"] <= 1.0 for row in out)
    assert out[-1]["id"] == "cold"


def testFuseOutputCarriesCoordinates():
    out = fuseRecallSources([
        _result("MoERetriever", [{"id": "m1", "score": 0.9}]),
        _result("KnowledgeRetriever", [{"id": "k1", "score": 0.7}]),
    ])

    assert {row["id"] for row in out["coordinates"]} == {"m1", "k1"}


def testUnifiedDedupUsesCoordinateCalibration():
    rows = [
        {"id": "hot", "content": "a", "score": 90, "scoreKind": "temperature"},
        {"id": "rel", "content": "b", "score": 0.9, "source": "knowledge"},
        {"id": "dup", "content": "a", "score": 1},
    ]

    ranked = UnifiedRetriever._dedup_rank(object.__new__(UnifiedRetriever), rows, 10)

    assert [row["id"] for row in ranked] == ["hot", "rel"]
    assert all("calibratedScore" in row for row in ranked)
