# -*- coding: utf-8 -*-
"""O5：离散码本（确定性 k-means）与 code 序列读数。

只做离线探索：把连续 embedding 编成离散 code，观察码本稳定性与频繁转移；
不写本体、不替代符号事实。初始化取输入前 k 条（无随机源，跨进程可复现）。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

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


def prototypeCandidates(
    model: Mapping[str, Any],
    vectors: Sequence[Sequence[float]],
    labels: Sequence[str],
    *,
    autoPromotePurity: float = 0.9,
    autoPromoteSupport: int = 2,
    labelResolver: Optional[
        Callable[[int, List[int]], Optional[Tuple[str, str, float]]]
    ] = None,
) -> List[Dict[str, Any]]:
    """把码本簇整理成候选原型；高纯度/足支持自动晋升，其余待审批。

    自动晋升只改候选状态，不写本体；标签由调用方提供，本模块不猜概念名。
    `labelResolver` 是可选标签增强缝：拿到 (`code`, 成员下标) 可返回
    (`suggestedLabel`, `labelSource`, `labelCoverage`)；默认不启用。
    """
    if len(vectors) != len(labels):
        raise ValueError("vectors/labels 长度不一致")
    grouped: Dict[int, List[int]] = {}
    for index, vector in enumerate(vectors):
        code = encodeVector(model, vector)
        grouped.setdefault(code, []).append(index)
    candidates: List[Dict[str, Any]] = []
    for code in sorted(grouped):
        indices = grouped[code]
        members = [str(labels[index]) for index in indices]
        counts: Dict[str, int] = {}
        for label in members:
            counts[label] = counts.get(label, 0) + 1
        suggested = sorted(counts, key=lambda name: (-counts[name], name))[0]
        purity = round(counts[suggested] / len(members), 4)
        labelSource = "member-label"
        labelCoverage = 1.0
        if labelResolver is not None:
            resolved = labelResolver(code, list(indices))
            if resolved is not None:
                suggested, labelSource, labelCoverage = resolved
        autoPromoted = (
            purity >= float(autoPromotePurity)
            and len(members) >= int(autoPromoteSupport)
        )
        candidates.append(
            {
                "code": code,
                "centroid": list(model["centroids"][code]),
                "support": len(members),
                "purity": purity,
                "suggestedLabel": suggested,
                "labelSource": labelSource,
                "labelCoverage": round(float(labelCoverage), 4),
                "status": "auto_promoted" if autoPromoted else "pending",
                # 成员下标供调用方映射回实体键（审批后绑定主体），本模块不猜 id。
                "memberIndices": list(indices),
            }
        )
    return candidates


def codeTransitions(codes: Sequence[int]) -> Dict[str, int]:
    """相邻 code 的转移计数，键形如 `0->1`。"""
    transitions: Dict[str, int] = {}
    for left, right in zip(codes, list(codes)[1:]):
        key = f"{int(left)}->{int(right)}"
        transitions[key] = transitions.get(key, 0) + 1
    return transitions
