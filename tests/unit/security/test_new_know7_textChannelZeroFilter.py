# -*- coding: utf-8 -*-
"""NEW-KNOW-7/A1：文本通道丢弃 0 分候选并按中文词元匹配。"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest


@pytest.fixture(autouse=True)
def _isolateSemanticSearch():
    from neurova.cognitive_layers.memory_layer import semantic_search as ssModule

    ssModule._reset_semantic_search()
    yield
    ssModule._reset_semantic_search()


@pytest.mark.asyncio
async def testTextChannelDropsZeroScoreAndMatchesChineseTerms():
    from neurova.cognitive_layers.memory_layer.channels.builtin.text import TextChannel

    mm = MagicMock()
    mm.get_all_memories.return_value = [
        {"id": "m1", "content": "机器学习算法与神经网络"},
        {"id": "m2", "content": "今天天气晴朗适合散步"},
    ]
    ch = TextChannel()
    results = await ch.retrieve("机器学习", limit=10, memory_manager=mm)
    assert [r.memory_id for r in results] == ["m1"], results
    assert all(r.score > 0 for r in results)
