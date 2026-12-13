# -*- coding: utf-8 -*-
"""M2：召回指标增加 reconstructionRecall（区分“相似但不可用”与“能补全”）。"""
from __future__ import annotations

from types import SimpleNamespace

from neurova.benchmark.recall_quality import run_recall_queries


class _Memory:
    def __init__(self, memory_id, content):
        self.memory_id = memory_id
        self.content = content


class _Engine:
    def __init__(self, contents):
        self._contents = contents

    def recall(self, query, limit=5, channels=None):
        return SimpleNamespace(
            recalled_memories=[
                _Memory(f"m{index}", content)
                for index, content in enumerate(self._contents)
            ]
        )


def testReconstructionRecallMeasuredWhenQueryHasValueToken():
    metrics, _ = run_recall_queries(
        _Engine(["预算 50万"]),
        [("general", "预算 50万是多少", "target", "")],
        {"target": "m0"},
    )

    assert metrics["reconstruction_state"] == "measured"
    assert metrics["reconstruction_recall"] == 1.0


def testReconstructionRecallDetectsMissingValue():
    metrics, _ = run_recall_queries(
        _Engine(["预算 80万"]),
        [("general", "预算 50万是多少", "target", "")],
        {"target": "m1"},
    )

    assert metrics["reconstruction_state"] == "measured"
    assert metrics["reconstruction_recall"] == 0.0


def testReconstructionUnevidencedWithoutMaskableToken():
    metrics, _ = run_recall_queries(
        _Engine(["我的停车位是 B12"]),
        [("general", "我的停车位是几号", "target", "")],
        {"target": "m0"},
    )

    assert metrics["reconstruction_state"] == "unevidenced"
    assert metrics["reconstruction_recall"] is None
