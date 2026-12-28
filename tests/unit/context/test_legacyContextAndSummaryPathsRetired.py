# -*- coding: utf-8 -*-
"""D03：上下文旧裁剪与记忆规则摘要死路径退役守卫。

`ContextCollector._apply_token_budget` 与 `MemoryCompressor._generate_rule_summary`
在仓内（含插件与动态属性调用）没有任何消费者；删掉裁剪方法后
`ContextCollector.max_tokens` 也只剩写入、无人读取，因此三者同批退役。
预算约束只保留在视图层（`SemanticMatchDrawer` / `ContextPool.draw`），
归档收集与规则压缩的活跃行为保持不变。
"""
from __future__ import annotations

import inspect

from neurova.cognitive_layers.memory_layer.compression import (
    CompressionStrategy,
    MemoryCompressor,
)
from neurova.context.collector import ContextCollector
from neurova.context.pool_models import ContextInput, ContextSource


def testLegacyCollectorTokenBudgetPathRetired():
    assert not hasattr(ContextCollector, "_apply_token_budget"), (
        "零消费者的旧归档裁剪方法 _apply_token_budget 必须退役"
    )
    parameters = inspect.signature(ContextCollector.__init__).parameters
    assert "max_tokens" not in parameters, (
        "裁剪退役后 ContextCollector 不得再接收只写不读的 max_tokens 参数"
    )

    collector = ContextCollector()
    assert not hasattr(collector, "max_tokens"), (
        "ContextCollector 不得保留只写不读的 max_tokens 字段"
    )
    longContent = "无损归档的完整正文" * 200
    collector.add_context(
        ContextInput(source=ContextSource.MEMORY, content=longContent, priority=70)
    )
    collector.add_context(
        ContextInput(source=ContextSource.USER_INPUT, content="当前输入", priority=90)
    )
    collected = collector.collect()
    assert len(collected) == 2, "归档收集不得按预算丢弃条目"
    assert [item.priority for item in collected] == [90, 70], "仍须按优先级降序排列"
    assert collected[1].content == longContent, "归档收集不得截断正文"


def testLegacyRuleSummaryPathRetired():
    assert not hasattr(MemoryCompressor, "_generate_rule_summary"), (
        "零消费者的旧规则摘要方法 _generate_rule_summary 必须退役"
    )
    assert hasattr(MemoryCompressor, "_rule_based_compression"), (
        "当前规则压缩主路径必须保留"
    )
    assert hasattr(MemoryCompressor, "_generate_llm_summary"), (
        "当前 LLM 摘要路径必须保留"
    )

    compressor = MemoryCompressor()
    memories = [
        {"id": "m1", "content": "用户喜欢喝咖啡和茶", "category": "preference", "temperature": 50.0},
        {"id": "m2", "content": "用户喜欢喝咖啡和茶", "category": "preference", "temperature": 50.0},
        {
            "id": "m3",
            "content": "这是一条足够长的独立记忆正文" * 5
            + "，用于确认规则压缩的活跃路径未受退役影响。",
            "category": "fact",
            "temperature": 50.0,
        },
    ]
    result = compressor.compress(memories, strategy=CompressionStrategy.RULE_BASED)
    assert result.strategy is CompressionStrategy.RULE_BASED
    assert result.original_count == 3
    assert result.compressed_count == 2
    assert result.details["duplicates_removed"] == 1
    assert result.details["short_memories_merged"] == 1
