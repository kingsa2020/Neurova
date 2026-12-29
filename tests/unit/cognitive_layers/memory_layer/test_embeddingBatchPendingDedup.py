# -*- coding: utf-8 -*-
"""M05：批量编码待算去重不得线性查重，并修正返回类型。

- 冷批大量唯一文本时，待算列表必须用保序字典/集合去重，不能对每个新文本
  做 `text not in pending` 的 O(n²) 比较；
- 返回向量严格按原始输入次序回填，重复文本只编码一次；
- 两处入口（`encode` / `encode_batch`）共用批量入口的缓存与结果。
"""
from __future__ import annotations

from typing import List, get_type_hints

import pytest

from neurova.cognitive_layers.memory_layer import unified_vector_store as uvs
from neurova.cognitive_layers.memory_layer.unified_vector_store import UnifiedVectorStore


@pytest.fixture
def cache_env(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_EMBEDDING_CACHE", str(tmp_path / "embedding_cache.json"))
    uvs.reset_embedding_cache()
    yield
    uvs.reset_embedding_cache()


class CountingText(str):
    comparisons = 0

    def __eq__(self, other):
        type(self).comparisons += 1
        return super().__eq__(other)

    __hash__ = str.__hash__


class CountingBatchEncoder:
    def __init__(self):
        self.model_name = "dedup-model"
        self.is_initialized = True
        self._dim = 2
        self.batch_calls = []
        self.single_calls = []

    def _vector(self, text: str):
        return [float(len(text)), float(ord(text[0]))]

    def encode(self, text: str):
        self.single_calls.append(text)
        return self._vector(text)

    def encode_batch(self, texts):
        self.batch_calls.append(list(texts))
        return [self._vector(text) for text in texts]


def testPendingDedupAvoidsQuadraticListComparisons(cache_env):
    store = UnifiedVectorStore(backend="tfidf")
    texts = [CountingText(f"cold-text-{i}") for i in range(100)]

    CountingText.comparisons = 0
    vectors = store.encode_batch(texts)

    assert len(vectors) == len(texts)
    assert CountingText.comparisons == 0, (
        f"冷批出现 {CountingText.comparisons} 次线性查重比较（旧实现 100 条为 4950 次）"
    )


def testDedupPreservesInputOrderAndEncodesUniqueOnce(cache_env):
    store = UnifiedVectorStore(backend="onnx")
    encoder = CountingBatchEncoder()
    store._encoder = encoder
    texts = ["乙", "甲", "乙", "丙", "甲"]

    first = store.encode_batch(texts)

    assert first == [encoder._vector(text) for text in texts]
    assert encoder.batch_calls == [["乙", "甲", "丙"]], (
        "批内重复文本必须只保留首次出现并只编码一次"
    )
    assert encoder.single_calls == []

    second = store.encode_batch(texts)
    assert second == first
    assert encoder.batch_calls == [["乙", "甲", "丙"]], "热批必须全部命中缓存"
    assert store.encode_batch([]) == []
    assert store.encode("甲") == first[1], "encode 必须与 encode_batch 同源"


def testEncodeBatchReturnAnnotationIsNestedVectorList():
    hints = get_type_hints(UnifiedVectorStore.encode_batch)
    assert hints["return"] == List[List[float]], (
        f"encode_batch 返回类型应为嵌套向量列表，实际 {hints['return']}"
    )
