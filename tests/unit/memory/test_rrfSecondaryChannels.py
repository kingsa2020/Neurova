# -*- coding: utf-8 -*-
"""RRF 非相关序通道分层（断点 4）。

断点（2026-12-19 复评 §0.3 #4）：`RRF_RANK_CHANNELS` 只含 TEXT/GRAPH/TEMPORAL，
temperature/category/emotion/voice 的行恒得 0 分垫底——D8 温度门/意图通道权重/
反馈回写对这四个通道的名次不生效，温度/情感/语音通道在融合层等于「只加行不计序」。

根因修法：RRF 主项仍只让相关序通道全额计名次；非相关序通道以有界降权项进入
rank 空间（保留权重/名次语义但不主导相关序），而非恒 0。
"""
from __future__ import annotations

import pytest

from neurova.cognitive_layers.memory_layer.neurova_recall import (
    NeurovaRecallEngine,
    RecallChannel,
    RecalledMemory,
)

pytestmark = pytest.mark.timeout(120)


def _engine():
    return NeurovaRecallEngine(
        memory_manager=None, use_plugins=False, fusion_mode="rrf",
    )


def _rows(ids):
    return [RecalledMemory(memory_id=mid, content=mid) for mid in ids]


def test_secondaryChannelRankOrdersRows():
    """仅命中温度通道的两行：高名次（rank1）必须排在 rank2 前，且分数为正。"""
    engine = _engine()
    rows = _rows(["a", "b"])
    ranks = {RecallChannel.TEMPERATURE: {"a": 2, "b": 1}}
    fused = engine._rrf_fusion(rows, ranks, {RecallChannel.TEMPERATURE: 0.3}, limit=5)
    assert [m.memory_id for m in fused] == ["b", "a"]
    assert fused[0].score > fused[1].score > 0.0


def test_secondaryWeightsChangeOrdering():
    """非相关序通道的意图权重决定排序：权重大者优先（反馈回写有实际效果）。"""
    engine = _engine()
    ranks = {
        RecallChannel.TEMPERATURE: {"a": 1},
        RecallChannel.EMOTION: {"b": 1},
    }
    highTemp = engine._rrf_fusion(
        _rows(["a", "b"]), ranks,
        {RecallChannel.TEMPERATURE: 0.4, RecallChannel.EMOTION: 0.1}, limit=5,
    )
    assert highTemp[0].memory_id == "a"
    highEmotion = engine._rrf_fusion(
        _rows(["a", "b"]), ranks,
        {RecallChannel.TEMPERATURE: 0.1, RecallChannel.EMOTION: 0.4}, limit=5,
    )
    assert highEmotion[0].memory_id == "b"


def test_primaryRankChannelStillBeatsSecondaryOnly():
    """主通道（相关序）弱命中仍压过仅次级通道命中：次级项必须有界不反客为主。"""
    engine = _engine()
    ranks = {
        RecallChannel.TEXT: {"p": 5},
        RecallChannel.TEMPERATURE: {"s": 1},
    }
    fused = engine._rrf_fusion(
        _rows(["p", "s"]), ranks,
        {RecallChannel.TEXT: 0.3, RecallChannel.TEMPERATURE: 0.5}, limit=5,
    )
    assert fused[0].memory_id == "p"
    assert fused[0].score > fused[1].score
