# -*- coding: utf-8 -*-
"""O5：离散码本（确定性 k-means）与 code 序列读数。

只做离线探索：把连续 embedding 编成离散 code，观察码本稳定性与频繁转移；
不写本体、不替代符号事实。初始化取输入前 k 条（无随机源，跨进程可复现）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence

DEFAULT_ITERATIONS = 20


def _squaredDistance(left: Sequence[float], right: Sequence[float]) -> float:
    return sum((float(a) - float(b)) ** 2 for a, b in zip(left, right))


def _nearest(centroids: Sequence[Sequence[float]], vector: Sequence[float]) -> int:
    bestIndex = 0
    bestDistance = float("inf")
    for index, centroid in enumerate(centroids):
        distance = _squaredDistance(centroid, vector)
        if distance < bestDistance:
            bestDistance = distance
            bestIndex = index
    return bestIndex


def buildCodebook(
    vectors: Sequence[Sequence[float]],
    *,
    k: int,
    iterations: int = DEFAULT_ITERATIONS,
) -> Dict[str, Any]:
    """确定性 k-means：前 k 条做初始质心，空簇保留旧质心。"""
    rows = [[float(value) for value in vector] for vector in (vectors or [])]
    if not rows:
        raise ValueError("空向量集无法建码本")
    dim = len(rows[0])
    if any(len(row) != dim for row in rows):
        raise ValueError("向量维度不一致")
    count = max(1, min(int(k), len(rows)))
    centroids = [list(row) for row in rows[:count]]
    assignments: List[int] = []
    rounds = 0
    for rounds in range(1, max(1, int(iterations)) + 1):
        nextAssignments = [_nearest(centroids, row) for row in rows]
        changed = nextAssignments != assignments
        assignments = nextAssignments
        sums = [[0.0] * dim for _ in range(count)]
        sizes = [0] * count
        for row, code in zip(rows, assignments):
            sizes[code] += 1
            for index, value in enumerate(row):
                sums[code][index] += value
        for code in range(count):
            if sizes[code]:
                centroids[code] = [
                    sums[code][index] / sizes[code] for index in range(dim)
                ]
        if not changed:
            break
    return {
        "k": count,
        "dim": dim,
        "centroids": centroids,
        "assignments": assignments,
        "iterations": rounds,
    }


def encodeVector(model: Mapping[str, Any], vector: Sequence[float]) -> int:
    return _nearest(model["centroids"], vector)


def encodeSequence(
    model: Mapping[str, Any], vectors: Sequence[Sequence[float]]
) -> List[int]:
    return [encodeVector(model, vector) for vector in vectors]


def codebookStability(runs: Sequence[Sequence[int]]) -> float:
    """同一批向量的 code 一致率（以第一轮为基准，按位置比较）。"""
    if not runs:
        return 0.0
    baseline = list(runs[0])
    if not baseline:
        return 0.0
    agree = 0
    total = 0
    for run in runs:
        length = min(len(baseline), len(run))
        total += len(baseline)
        agree += sum(
            1 for index in range(length) if int(run[index]) == int(baseline[index])
        )
    return round(agree / total, 4) if total else 0.0


def codeTransitions(codes: Sequence[int]) -> Dict[str, int]:
    """相邻 code 的转移计数，键形如 `0->1`。"""
    transitions: Dict[str, int] = {}
    for left, right in zip(codes, list(codes)[1:]):
        key = f"{int(left)}->{int(right)}"
        transitions[key] = transitions.get(key, 0) + 1
    return transitions
