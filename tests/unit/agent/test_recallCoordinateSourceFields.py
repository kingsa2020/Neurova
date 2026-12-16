# -*- coding: utf-8 -*-
"""M1 坐标 recency/scope：从真实行字段补齐，不靠调用方手工塞。"""
from __future__ import annotations

from neurova.agent.memory_retrieval_chain import RetrievalQuality, RetrievalResult
from neurova.agent.recall_coordinate import recallCoordinates


def _result(source, rows):
    return RetrievalResult(
        memories=rows, source=source, quality=0.5,
        quality_level=RetrievalQuality.FAIR, retrieval_time=0.0,
    )


def testRecallCoordinatesCarryRecencyFromRowTimestamps():
    coords = recallCoordinates([
        _result("MoERetriever", [
            {
                "id": "m1", "score": 0.9,
                "last_accessed_at": "2026-12-01T00:00:00+00:00",
                "created_at": "2026-11-01T00:00:00+00:00",
            },
            {
                "id": "m2", "score": 0.8,
                "created_at": "2026-11-02T00:00:00+00:00",
            },
            {"id": "m3", "score": 0.7, "recency": 0.25},
        ]),
    ])

    byId = {row["id"]: row for row in coords}
    assert byId["m1"]["recency"] == "2026-12-01T00:00:00+00:00"
    assert byId["m2"]["recency"] == "2026-11-02T00:00:00+00:00"
    assert byId["m3"]["recency"] == 0.25


def testRecallCoordinatesCarryScopeFromMetadataOrRow():
    coords = recallCoordinates([
        _result("KnowledgeRetriever", [
            {"id": "k1", "score": 0.9, "metadata": {"chat_scope": "group"}},
            {"id": "k2", "score": 0.8, "metadata": {"scope": ["agent-a", "user-1", "direct"]}},
            {"id": "k3", "score": 0.7, "scope": "tenant:team"},
            {"id": "k4", "score": 0.6},
        ]),
    ])

    byId = {row["id"]: row for row in coords}
    assert byId["k1"]["scope"] == "group"
    assert byId["k2"]["scope"] == "agent-a:user-1:direct"
    assert byId["k3"]["scope"] == "tenant:team"
    assert byId["k4"]["scope"] == ""
