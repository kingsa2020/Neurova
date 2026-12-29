# -*- coding: utf-8 -*-
"""D7/ A1 文本通道：中文分词统一（knowledge.search.tokenize）+ 稠密兜底。

历史红灯：旧实现用不重叠 2~4 字窗口切词，查询"仓库的温湿度传感器是什么
型号"与正文"仓库温湿度传感器型号是 SHT31"差一个"的"字便窗口错位、零
交集；A1 已把切词收口到 knowledge.search.tokenize（jieba 词级切分），
"仓库/温湿度/传感器/型号"可正确命中，词法候选不再依赖粒子位置。
仍保留"词法候选为空 → 稠密相似度兜底 ≥0.5"路径，防止其它错位查询丢召回。
"""
from __future__ import annotations

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

QUERY = "仓库的温湿度传感器是什么型号"
CONTENT = "仓库温湿度传感器型号是 SHT31"


@pytest.fixture()
def engine_with_corpus(tmp_path):
    from neurova.core.cancel_token import clearTurnCancelToken
    from neurova.cognitive_layers.memory_layer.semantic_search import reset_semantic_search

    clearTurnCancelToken()
    reset_semantic_search()
    manager = MemoryManager(
        db_path=str(tmp_path / "kw.db"), agent_id="kw", enable_buffer=False
    )
    mem_id = manager.remember(
        content=CONTENT, memory_type="semantic", metadata={"chat_scope": "direct"}
    )
    engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False)
    yield manager, engine, mem_id
    reset_semantic_search()
    clearTurnCancelToken()


def test_keyword_lane_matches_particle_shift_and_stays_precise(engine_with_corpus):
    """词法倒排走统一中文分词：粒子错位仍命中目标，无关查询保持 0。"""
    manager, engine, mem_id = engine_with_corpus
    from neurova.cognitive_layers.memory_layer.semantic_search import (
        get_semantic_search,
    )

    search = get_semantic_search()
    assert search.search_by_keywords(QUERY, limit=5) == [mem_id]
    assert search.search_by_keywords("完全无关的外星飞船燃料", limit=5) == []


def test_text_channel_dense_fallback_finds_target(engine_with_corpus):
    """词法候选为空 → 稠密相似度兜底必须找到目标记忆。"""
    manager, engine, mem_id = engine_with_corpus
    out = engine._channel_text(QUERY, limit=5)
    ids = [m.memory_id for m in out]
    assert mem_id in ids, f"兜底未找到目标：{ids}"
    assert out[0].memory_id == mem_id
    assert all(m.score >= 0.5 for m in out)


def test_fallback_channel_is_text(engine_with_corpus):
    manager, engine, mem_id = engine_with_corpus
    out = engine._channel_text(QUERY, limit=5)
    assert all(m.channel.value == "text" for m in out)
