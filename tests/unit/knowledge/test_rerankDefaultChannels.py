"""A2：默认精排权重覆盖 tfidf/graph，模型降级如实标注。

根因：
- WeightRerankRunner 默认权重只有 bm25/vector/fts，只命中 tfidf/graph 的候选得 0 分；
- 主路 docs 未带 graph 通道分；
- ModelRerankRunner provider 失败回落到加权后，主路仍把 rerank_method 标成 "model"。
"""

import pytest

from neurova.knowledge.rerank.main_path import (
    MAIN_RERANK_ENV,
    MainPathRerankConfig,
    refineMainPathResults,
)
from neurova.knowledge.rerank.weight_rerank_runner import WeightRerankRunner


def _row(kid, *, tfidf=0.0, bm25=0.0, fts=0.0, vector=0.0, graph=0.0):
    return {
        "knowledge_id": kid,
        "title": kid,
        "content": "正文 " + kid,
        "score": 0.01,
        "rrf_score": 0.01,
        "confidence_breakdown": {
            "tfidf": tfidf,
            "bm25": bm25,
            "fts": fts,
            "vector": vector,
            "graph": graph,
            "rrf": 0.01,
        },
    }


class TestDefaultWeightsCoverLexicalChannels:
    def test_defaultWeightsIncludeTfidfAndGraph(self):
        weights = WeightRerankRunner.DEFAULT_WEIGHTS
        assert weights.get("tfidf", 0.0) > 0
        assert weights.get("graph", 0.0) > 0

    def test_defaultWeightRunnerScoresTfidfOnlyCandidate(self):
        docs = [
            {"index": 0, "id": "tfidf-high", "tfidf": 0.9},
            {"index": 1, "id": "tfidf-low", "tfidf": 0.1},
        ]
        scored = WeightRerankRunner().rerank("q", docs)
        assert scored[0]["doc"]["id"] == "tfidf-high"
        assert scored[0]["score"] > 0

    def test_defaultWeightRunnerScoresGraphOnlyCandidate(self):
        docs = [
            {"index": 0, "id": "graph-low", "graph": 0.2},
            {"index": 1, "id": "graph-high", "graph": 0.8},
        ]
        scored = WeightRerankRunner().rerank("q", docs)
        assert scored[0]["doc"]["id"] == "graph-high"
        assert scored[0]["score"] > 0


class TestMainPathCarriesGraphAndRanksLexicalHits:
    def test_graphBreakdownFlowsToRunnerAndRanks(self, monkeypatch):
        monkeypatch.setenv(MAIN_RERANK_ENV, "on")
        rows = [
            _row("tfidf-only", tfidf=0.9),
            _row("graph-only", graph=0.8),
            _row("zero", bm25=0.0),
        ]

        out, note = refineMainPathResults("查询", rows, limit=3)

        assert note is None
        byId = {r["knowledge_id"]: r for r in out}
        assert byId["tfidf-only"]["rerank_score"] > 0
        assert byId["graph-only"]["rerank_score"] > 0
        assert byId["zero"]["rerank_score"] == 0.0
        assert out[0]["knowledge_id"] in {"tfidf-only", "graph-only"}


class TestModelFallbackLabelledHonestly:
    def test_providerFailureFallbackStampsWeightAndNote(self, monkeypatch):
        monkeypatch.setenv(MAIN_RERANK_ENV, "on")
        rows = [
            _row("a", bm25=0.2),
            _row("b", bm25=0.8),
        ]

        def badProvider(query, texts):
            raise RuntimeError("model backend down")

        config = MainPathRerankConfig(
            enabled=True, method="model", weights={"bm25": 1.0}
        )
        out, note = refineMainPathResults(
            "查询", rows, limit=2, config=config,
            providerResolver=lambda name: badProvider,
        )

        assert [r["knowledge_id"] for r in out] == ["b", "a"]
        assert {r["rerank_method"] for r in out} == {"weight"}, (
            "provider 失败后实际是加权回落，不得标成 model"
        )
        assert note and note.get("requested") == "model"
        assert "model backend down" in str(note.get("reason", ""))
