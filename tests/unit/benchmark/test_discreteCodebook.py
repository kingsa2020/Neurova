# -*- coding: utf-8 -*-
"""O5：离散码本（确定性 k-means）与 code 序列读数（离线探索）。"""
from __future__ import annotations

from neurova.benchmark.discrete_codebook import (
    buildCodebook,
    codebookStability,
    codeTransitions,
    encodeSequence,
    encodeVector,
)


def _vectors():
    return [
        [0.0, 0.0],
        [0.1, 0.0],
        [10.0, 10.0],
        [10.1, 10.0],
    ]


def testCodebookSeparatesTwoClusters():
    model = buildCodebook(_vectors(), k=2)

    assert model["k"] == 2
    assert encodeVector(model, [0.05, 0.0]) == 0
    assert encodeVector(model, [10.05, 10.0]) == 1


def testEncodeSequenceIsStableAcrossRuns():
    model = buildCodebook(_vectors(), k=2)

    first = encodeSequence(model, _vectors())
    second = encodeSequence(model, _vectors())

    assert first == second == [0, 0, 1, 1]
    assert codebookStability([first, second]) == 1.0


def testCodeTransitionsCountAdjacentPairs():
    assert codeTransitions([0, 0, 1, 1, 0]) == {
        "0->0": 1,
        "0->1": 1,
        "1->1": 1,
        "1->0": 1,
    }


def testKIsClampedToVectorCount():
    model = buildCodebook(_vectors(), k=10)

    assert model["k"] == 4


def testEmptyInputIsRejected():
    try:
        buildCodebook([], k=2)
    except ValueError as exc:
        assert "空" in str(exc)
    else:
        raise AssertionError("空输入必须显式拒绝")
