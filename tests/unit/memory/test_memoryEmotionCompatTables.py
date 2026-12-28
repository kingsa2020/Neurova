# -*- coding: utf-8 -*-
"""D04：记忆兼容包情感表不得再导出恒为空映射。

`neurova.memory` 关键词表必须由 `emotion_taxonomy` 单一事实源按既有标签投影；
无权威来源的 `EMOTION_WEIGHTS` 空字典兜底明确退役，避免消费者把符号失配
误读成「没有数据」。
"""
from __future__ import annotations

from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_MEMORY_INIT = _REPO / "neurova" / "memory" / "__init__.py"


def testCompatEmotionKeywordsProjectedFromSingleTaxonomy():
    import neurova.memory as memoryNamespace
    from neurova.cognitive_layers import emotion_taxonomy as tax

    keywords = memoryNamespace.EMOTION_KEYWORDS
    assert isinstance(keywords, dict) and keywords, "兼容包关键词表不得为空字典"
    assert set(keywords) == set(tax.ALL_EMOTION_LABELS), (
        "兼容包关键词表必须按 emotion_taxonomy 既有标签全集投影"
    )
    for label in tax.ALL_EMOTION_LABELS:
        assert keywords[label] == list(tax.EMOTION_KEYWORDS[label]), (
            f"标签 {label} 的关键词与分类词表单源不一致"
        )
        assert isinstance(keywords[label], list), "兼容投影值应为独立 list 副本"


def testWeightTableExplicitlyRetiredWithoutEmptyFallback():
    import neurova.memory as memoryNamespace

    assert not hasattr(memoryNamespace, "EMOTION_WEIGHTS"), (
        "无权威来源的 EMOTION_WEIGHTS 空字典兜底必须退役"
    )
    assert "EMOTION_WEIGHTS" not in memoryNamespace.__all__

    with pytest.raises(ImportError):
        exec("from neurova.memory import EMOTION_WEIGHTS", {})

    source = _MEMORY_INIT.read_text(encoding="utf-8")
    assert "EMOTION_WEIGHTS = {}" not in source
    assert "from neurova.cognitive_layers.emotion_context_layer.emotion import" not in source, (
        "不得再尝试导入不存在的情感上下文模块并以空表兜底"
    )
