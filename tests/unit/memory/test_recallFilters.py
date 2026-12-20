# -*- coding: utf-8 -*-
"""HS-04 召回过滤：tags 严格匹配/排除与 minScore（升级计划 波 1 / AO-4⑤）。

钉住的契约：
- ``normalizeRecallFilters``：canonical 键 tagsAny/tagsAll/tagsExclude/minScore；
  tag 归一 trim+casefold+去空+去重；未知键/类型错误/负 minScore 显式抛
  RecallFilterError（ValueError）；空过滤视作 None；
- tag 过滤在去重后、融合前（``_fuseResults`` 内，两条 phase1 路径共用）：
  tagsAny 交集非空、tagsAll 全含、tagsExclude 命中任一即剔除；tag 来源=当前
  请求作用域行的 metadata.tags（manager.get_memory 归属门，跨作用域行读不到标签）；
- minScore 在融合/重排后过滤，并记 ``last_trace["min_score_filter"]``；
- 检索 API（``/v1/enhanced-memory-search/search``）可选 ``filters``；缺省不传
  额外 kwargs、响应逐字段不变；坏 filters 请求边界 4xx。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


def _recall():
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr
    return nr


def test_normalizeRecallFiltersAndInvalidRejected():
    nr = _recall()
    normalized = nr.normalizeRecallFilters({
        "tagsAny": [" A ", "a", "", "Work"],
        "tagsAll": None,
        "tagsExclude": ["X"],
        "minScore": 0.4,
    })
    assert normalized == {
        "tagsAny": ["a", "work"],
        "tagsAll": [],
        "tagsExclude": ["x"],
        "minScore": 0.4,
    }
    assert nr.normalizeRecallFilters(None) is None
    assert nr.normalizeRecallFilters({"tagsAny": []}) is None
    for bad in (
        {"tagsAny": "a"},
        {"tagsAll": [1]},
        {"minScore": -1},
        {"minScore": "0.5"},
        {"minScore": True},
        {"unknown": []},
        [],
    ):
        with pytest.raises(ValueError):
            nr.normalizeRecallFilters(bad)


def _probeEngine(tmp_path, results):
    from neurova.cognitive_layers.memory_layer.channels.base import ChannelMetadata, ChannelResult
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    nr = _recall()
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agentA")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        rows = {
            "a": manager.remember("甲方案记录", metadata={"tags": ["Work", "urgent"]}),
            "b": manager.remember("乙方案记录", metadata={"tags": ["work"]}),
            "c": manager.remember("丙方案记录", metadata={"tags": ["personal"]}),
        }
    with manager.request_scope(neuser_id="bob", user_id="bob"):
        rows["d"] = manager.remember("丁方案记录（bob 作用域）", metadata={"tags": ["work"]})

    class _ProbeChannel:
        metadata = ChannelMetadata(name="text", display_name="text", description="text")

        async def retrieve(self, **kwargs):
            return [
                ChannelResult(memory_id=rows[key], content=f"{key}方案记录", score=score, channel="text")
                for key, score in results
            ]

    class _ProbeRegistry:
        def __init__(self, channels):
            self.channels = channels

        def get_active(self):
            return list(self.channels)

    engine = nr.NeurovaRecallEngine(
        memory_manager=manager,
        use_plugins=True,
        registry=_ProbeRegistry([_ProbeChannel()]),
        fusion_mode="rrf",
    )
    return engine, manager, rows


def test_engineTagFiltersBeforeFusionWithinScope(tmp_path):
    nr = _recall()
    engine, manager, rows = _probeEngine(
        tmp_path, [("a", 0.9), ("b", 0.8), ("c", 0.7), ("d", 0.6)],
    )
    channels = [nr.RecallChannel.TEXT]
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        anyWork = engine.recall_flat(query="方案", limit=10, channels=channels,
                                     filters={"tagsAny": ["work"]})
        # d 属 bob 作用域：tag 读取经 get_memory 归属门→读不到标签→被 tagsAny 排除
        assert {m.memory_id for m in anyWork} == {rows["a"], rows["b"]}
        assert engine.last_trace.get("tag_filter", {}).get("after") == 2

        allWorkUrgent = engine.recall_flat(query="方案", limit=10, channels=channels,
                                           filters={"tagsAll": ["WORK", "urgent"]})
        assert [m.memory_id for m in allWorkUrgent] == [rows["a"]]

        excludeUrgent = engine.recall_flat(query="方案", limit=10, channels=channels,
                                           filters={"tagsExclude": ["urgent"]})
        # d 属 bob 作用域：标签读取经 get_memory 归属门拿不到标签——tagsExclude 不按
        # 越权行的标签排除（真实通道已在作用域内过滤；此探针故意越权投喂验证归属门）
        assert {m.memory_id for m in excludeUrgent} == {rows["b"], rows["c"], rows["d"]}

        combined = engine.recall_flat(query="方案", limit=10, channels=channels,
                                      filters={"tagsAny": ["work"], "tagsExclude": ["urgent"]})
        assert [m.memory_id for m in combined] == [rows["b"]]


def test_engineMinScoreFiltersAfterFusionAndRecordsTrace(tmp_path):
    nr = _recall()
    engine, manager, rows = _probeEngine(tmp_path, [("a", 0.9), ("b", 0.8), ("c", 0.7)])
    channels = [nr.RecallChannel.TEXT]
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        unfiltered = engine.recall_flat(query="方案", limit=10, channels=channels)
        scores = sorted((m.score for m in unfiltered), reverse=True)
        assert len(unfiltered) == 3 and scores[0] > scores[1]
        threshold = (scores[0] + scores[1]) / 2
        filtered = engine.recall_flat(
            query="方案", limit=10, channels=channels,
            filters={"minScore": threshold},
        )
        assert [m.memory_id for m in filtered] == [
            next(m.memory_id for m in unfiltered if m.score == scores[0])
        ]
        summary = engine.last_trace.get("min_score_filter") or {}
        assert summary.get("before") == 3 and summary.get("after") == 1


def test_engineRecallAppliesFiltersAndMetadata(tmp_path):
    nr = _recall()
    engine, manager, rows = _probeEngine(tmp_path, [("a", 0.9), ("b", 0.8), ("c", 0.7)])
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        result = engine.recall(
            query="方案", limit=5, channels=[nr.RecallChannel.TEXT],
            filters={"tagsAny": ["work"]},
        )
    ids = {m.memory_id for m in result.recalled_memories}
    assert ids <= {rows["a"], rows["b"]}
    assert "filters" in result.metadata
    assert (engine.last_trace.get("tag_filter") or {}).get("after") <= 2


def test_searchApiPassesFiltersOnlyWhenRequested(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api import endpoints as endpoints_mod
    from neurova.api.endpoints.enhanced_memory_search_api import router
    from tests.auth_headers import overrideIdentity

    nr = _recall()
    calls = []

    class Engine:
        fusion_mode = "rrf"
        last_trace = {
            "tag_filter": {"before": 2, "after": 1},
            "min_score_filter": {"minScore": 0.1, "before": 1, "after": 1},
        }

        def recall_flat(self, query, limit=20, **kwargs):
            calls.append({"query": query, "limit": limit, "kwargs": dict(kwargs)})
            return [
                nr.RecalledMemory(memory_id="a", content="甲", score=0.9,
                                  channel=nr.RecallChannel.TEXT, metadata={}),
            ]

    engine = Engine()
    agent = SimpleNamespace(
        memory_agent=SimpleNamespace(recall_engine=engine),
        config=SimpleNamespace(owner_user_id="u1"),
    )
    monkeypatch.setattr(endpoints_mod, "_app_state", {
        "agents": {"agent-a": agent}, "default_agent_id": "agent-a",
    })
    app = FastAPI()
    app.state.agents = {"agent-a": agent}
    app.include_router(router, prefix="/v1/enhanced-memory-search")
    overrideIdentity(app, {"user_id": "u1", "username": "u1", "role": "user", "neuser_id": "u1"})

    with TestClient(app) as client:
        base = client.post("/v1/enhanced-memory-search/search", json={"query": "方案"})
        assert base.status_code == 200, base.text
        assert calls[-1]["kwargs"] == {}

        got = client.post(
            "/v1/enhanced-memory-search/search",
            json={
                "query": "方案",
                "filters": {
                    "tags_any": [" Work "],
                    "tags_exclude": ["urgent"],
                    "min_score": 0.1,
                },
            },
        )
        assert got.status_code == 200, got.text
        assert calls[-1]["kwargs"] == {
            "filters": {
                "tagsAny": [" Work "],
                "tagsAll": [],
                "tagsExclude": ["urgent"],
                "minScore": 0.1,
            }
        }

        for bad_filters in (
            {"tags_any": "work"},
            {"min_score": -1},
            {"min_score": "0.5"},
            {"bogus": 1},
        ):
            bad = client.post(
                "/v1/enhanced-memory-search/search",
                json={"query": "方案", "filters": bad_filters},
            )
            assert 400 <= bad.status_code < 500, f"{bad_filters} → {bad.status_code} {bad.text[:160]}"
