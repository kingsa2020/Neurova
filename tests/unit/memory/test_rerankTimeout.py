# -*- coding: utf-8 -*-
"""A7：记忆重排超时门——重排器挂起/超时须 fail-open 回退融合序并留痕。"""
from __future__ import annotations

import threading
import time

import pytest

from neurova.cognitive_layers.memory_layer.neurova_recall import (
    NeurovaRecallEngine,
    RecalledMemory,
)


def _rows():
    return [
        RecalledMemory(memory_id="m1", content="甲", score=0.9),
        RecalledMemory(memory_id="m2", content="乙", score=0.8),
        RecalledMemory(memory_id="m3", content="丙", score=0.7),
    ]


def test_rerankerTimeoutFailsOpenAndKeepsFusionOrder(monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_TIMEOUT_SECONDS", "0.05")
    release = threading.Event()

    def slowReranker(query, memories):
        release.wait(timeout=1.0)
        return [m.memory_id for m in reversed(memories)]

    engine = NeurovaRecallEngine(
        memory_manager=None, use_plugins=False, reranker_fn=slowReranker,
    )
    rows = _rows()
    started = time.monotonic()
    out = engine._apply_reranker("查询", rows)
    elapsed = time.monotonic() - started
    try:
        assert elapsed < 0.4, (
            f"重排超时门未生效：阻塞 {elapsed:.3f}s（阈值 0.05s）"
        )
        assert [m.memory_id for m in out] == ["m1", "m2", "m3"], (
            "超时必须 fail-open 保留融合序"
        )
        assert engine.last_trace.get("reranker_failed") is True, (
            f"超时降级必须留痕：{engine.last_trace}"
        )
        assert engine.last_trace.get("reranker_timeout") is True, (
            f"超时原因应可区分于抛错：{engine.last_trace}"
        )
    finally:
        release.set()


def test_rerankerTimeoutConfigRejectsInvalidValue(monkeypatch):
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr

    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_TIMEOUT_SECONDS", "not-a-number")
    assert nr.memoryRerankTimeoutSeconds() == nr.MEMORY_RERANK_TIMEOUT_SECONDS
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_TIMEOUT_SECONDS", "0")
    assert nr.memoryRerankTimeoutSeconds() == nr.MEMORY_RERANK_TIMEOUT_SECONDS
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_TIMEOUT_SECONDS", "0.25")
    assert nr.memoryRerankTimeoutSeconds() == pytest.approx(0.25)
