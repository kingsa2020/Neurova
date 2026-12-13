# -*- coding: utf-8 -*-
"""O5：离散码本（确定性 k-means）与 code 序列读数（离线探索）。"""
from __future__ import annotations

from neurova.benchmark.discrete_codebook import (
    buildCodebook,
    codebookStability,
    codeTransitions,
    encodeSequence,
    encodeVector,
    prototypeCandidates,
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


def testPrototypeCandidatesSummarizeCodeClusters():
    model = buildCodebook(_vectors(), k=2)
    labels = ["Order", "Order", "Invoice", "Invoice"]

    candidates = prototypeCandidates(model, _vectors(), labels)

    assert len(candidates) == 2
    assert all(item["status"] == "auto_promoted" for item in candidates)
    assert {item["suggestedLabel"] for item in candidates} == {"Order", "Invoice"}
    assert all(item["support"] == 2 for item in candidates)
    assert all(item["purity"] == 1.0 for item in candidates)


def testPrototypeCandidatesReportMixedPurity():
    model = buildCodebook(_vectors(), k=2)
    labels = ["Order", "Invoice", "Invoice", "Invoice"]

    candidates = prototypeCandidates(model, _vectors(), labels)

    purities = sorted(item["purity"] for item in candidates)
    assert purities == [0.5, 1.0]
    statuses = sorted(item["status"] for item in candidates)
    assert statuses == ["auto_promoted", "pending"]


def testLowSupportCandidateStaysPending():
    model = buildCodebook(_vectors(), k=4)

    candidates = prototypeCandidates(model, _vectors(), ["Order", "Order", "Invoice", "Invoice"], autoPromoteSupport=2)

    assert all(item["support"] == 1 for item in candidates)
    assert all(item["status"] == "pending" for item in candidates)


def testEmptyInputIsRejected():
    try:
        buildCodebook([], k=2)
    except ValueError as exc:
        assert "空" in str(exc)
    else:
        raise AssertionError("空输入必须显式拒绝")
