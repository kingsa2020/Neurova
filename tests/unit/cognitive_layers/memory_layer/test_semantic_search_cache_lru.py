# -*- coding: utf-8 -*-
"""B10：SemanticSearch 嵌入缓存必须有界（LRU）。

缺陷实形：`_cache: Dict[str, List[float]]` 无上限，进程常驻期间每种不同文本
都会永久占一份向量；同时没有任何锁保护，并发读写同一 dict。

判据：
1. 容量常量默认 4096，写入超过容量后按 LRU 淘汰最旧 key；
2. 命中会刷新最近使用顺序（近期命中键不被先淘汰）；
3. 重复访问同一 key 不重复增长；并发读写不抛异常且容量有界。
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from neurova.cognitive_layers.memory_layer.semantic_search import SemanticSearch


class _FakeEmbedding:
    """只暴露 encode 的最小嵌入模型替身（不触碰真实模型）。"""

    def __init__(self):
        self.calls = []
        self._lock = threading.Lock()

    def encode(self, text):
        with self._lock:
            self.calls.append(text)
        return [float(len(text)), 1.0]

    @property
    def call_count(self):
        with self._lock:
            return len(self.calls)


def _make_search():
    fake = _FakeEmbedding()
    search = SemanticSearch(embedding_model=fake, use_embedding=True)
    return search, fake


class TestSemanticSearchCacheBounded:
    def test_default_capacity_constant_and_ordered_cache(self):
        search, _ = _make_search()
        assert search._EMBEDDING_CACHE_CAPACITY == 4096
        assert isinstance(search._cache, OrderedDict)

    def test_embedding_cache_evicts_oldest_when_capacity_exceeded(self):
        search, fake = _make_search()
        search._EMBEDDING_CACHE_CAPACITY = 3

        for text in ("a", "b", "c", "d", "e"):
            search._get_embedding(text)

        assert len(search._cache) == 3, (
            f"缓存超过容量未淘汰：len={len(search._cache)}"
        )
        before = fake.call_count
        search._get_embedding("a")
        assert fake.call_count == before + 1, "最旧 key 'a' 应已淘汰并重新编码"
        assert len(search._cache) == 3

    def test_recent_hit_is_retained_by_lru(self):
        search, fake = _make_search()
        search._EMBEDDING_CACHE_CAPACITY = 3

        for text in ("a", "b", "c"):
            search._get_embedding(text)
        # 命中 a，刷新为最近使用；此后 d 应淘汰 b 而非 a
        before_hit = fake.call_count
        search._get_embedding("a")
        assert fake.call_count == before_hit, "命中缓存不应重新编码"

        search._get_embedding("d")
        assert len(search._cache) == 3

        before_a = fake.call_count
        search._get_embedding("a")
        assert fake.call_count == before_a, "最近命中的 a 不应被淘汰"

        before_b = fake.call_count
        search._get_embedding("b")
        assert fake.call_count == before_b + 1, "最旧的 b 应被 d 淘汰并重编码"

    def test_repeated_access_does_not_grow_cache(self):
        search, fake = _make_search()
        search._EMBEDDING_CACHE_CAPACITY = 8
        for _ in range(100):
            search._get_embedding("same-text")
        assert len(search._cache) == 1
        assert fake.call_count == 1

    def test_concurrent_read_write_is_bounded_and_safe(self):
        search, fake = _make_search()
        search._EMBEDDING_CACHE_CAPACITY = 32

        def worker(idx):
            for j in range(40):
                search._get_embedding(f"t-{(idx * 7 + j) % 64}")

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(worker, i) for i in range(8)]
            for f in futures:
                f.result()

        assert len(search._cache) <= 32, (
            f"并发写入后缓存越界：len={len(search._cache)}"
        )
        assert all(isinstance(v, list) and len(v) == 2 for v in search._cache.values())
