# -*- coding: utf-8 -*-
"""S1：shadow 融合必须复制输入，不得改写旧 score/last_trace（M1 A 方案）。

红灯判据：`shadowFuseRecallSources` 缺失或原地改写 `RecalledMemory.score` /
`trace` 时失败；绿灯判据：shadow 前后旧结果、旧 trace 逐字段相等，且 shadow
使用秩而非 legacy score 排序。
"""
from __future__ import annotations

from neurova.agent.recall_coordinate import shadowFuseRecallSources
from neurova.cognitive_layers.memory_layer.neurova_recall import (
    RecallChannel,
    RecalledMemory,
)


def _memory(mid: str, score: float) -> RecalledMemory:
    return RecalledMemory(
        memory_id=mid, content=mid, score=score, channel=RecallChannel.TEXT
    )


def testShadowDoesNotMutateLegacyScoresOrTrace():
    legacy = [_memory("a", 90.0), _memory("b", 50.0)]
    snapshot = [(m.memory_id, m.score) for m in legacy]
    trace = {"fusion_mode": "legacy", "final_top": ["a"]}

    out = shadowFuseRecallSources(
        legacy,
        [
            {"source": "text", "ranked": [("b", 50.0), ("a", 90.0)]},
            {"source": "graph", "ranked": [("a", 90.0)]},
        ],
        limit=2,
        trace=trace,
    )

    assert [(m.memory_id, m.score) for m in legacy] == snapshot
    assert trace == {"fusion_mode": "legacy", "final_top": ["a"]}
    assert [row.memory_id for row in out["shadow"]] == ["a", "b"]
    assert out["shadow"][0] is not legacy[0]
    assert out["divergence"]["traceUnchanged"] is True
    assert out["divergence"]["topOverlap"] == 1.0
    assert out["divergence"]["kendallTau"] == 1.0


def testShadowUsesRankNotLegacyScore():
    legacy = [_memory("hot", 100.0), _memory("relevant", 1.0)]

    out = shadowFuseRecallSources(
        legacy,
        [{"source": "text", "ranked": [("relevant", 1.0), ("hot", 100.0)]}],
        limit=2,
    )

    assert [row.memory_id for row in out["shadow"]] == ["relevant", "hot"]
    assert out["divergence"]["topOverlap"] == 1.0
    assert out["divergence"]["kendallTau"] == -1.0


def testShadowHonestWhenNoRoutes():
    legacy = [_memory("a", 90.0)]

    out = shadowFuseRecallSources(legacy, [], limit=1)

    assert out["shadow"] == []
    assert [(m.memory_id, m.score) for m in legacy] == [("a", 90.0)]
