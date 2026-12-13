# -*- coding: utf-8 -*-
"""M2 掩码重建探针：掩掉 episode 的数值/实体 token，看邻接记忆能否补全。

确定性实现，不接 LLM：token 抽取用正则（数字 + 常用单位），重建只认
"邻接记忆文本里是否仍有同一 token"。指标：
- `reconstructionRecall`：被掩 token 中能从邻接记忆读回的比例；
- `missingPremiseRate`：补不回来的比例；
- `leakRate`：掩码后原文 token 仍残留的比例（应为 0）。

用途（后续接线）：巩固合并前判断"被丢弃变体的细节能否从保留行重建"；
召回质量除相似度外报 `reconstructionRecall`。
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Sequence

MASK_PLACEHOLDER = "[MASK]"

#: 数字 + 可选单位；单位闭集只收本仓常见量纲，避免把普通汉字吞进来。
_TOKEN_PATTERN = re.compile(
    r"\d+(?:\.\d+)?\s*(?:万|亿|千|百|元|块|%|天|年|月|日|小时|分钟|公里|kg|g)?"
)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).casefold()


def extractMaskableTokens(text: str) -> List[str]:
    """按出现序抽确定性 token（同值去重，保留首次位置）。"""
    tokens = [match.group(0).strip() for match in _TOKEN_PATTERN.finditer(str(text or ""))]
    return list(dict.fromkeys(token for token in tokens if token))


def maskAndReconstruct(
    episode: str,
    maskRatio: float,
    *,
    neighbors: Sequence[str] = (),
    maskTokens: Iterable[str] | None = None,
) -> Dict[str, Any]:
    """掩掉 `maskRatio` 比例的 token，返回重建指标与掩码文本。

    `maskTokens` 显式给定时优先（便于测试/精确掩码）；否则走正则抽取。
    比例夹在 0..1；向上取整，保证 >0 的掩码至少掩一个 token。
    """
    tokens = (
        list(maskTokens)
        if maskTokens is not None
        else extractMaskableTokens(episode)
    )
    tokens = list(dict.fromkeys(str(token) for token in tokens if str(token)))
    ratio = min(1.0, max(0.0, float(maskRatio)))
    count = int(math.ceil(len(tokens) * ratio)) if tokens else 0
    selected = tokens[:count]

    maskedText = str(episode or "")
    for token in selected:
        maskedText = maskedText.replace(token, MASK_PLACEHOLDER, 1)

    neighborText = _normalize(" ".join(str(n) for n in (neighbors or ())))
    reconstructed = [
        token for token in selected if _normalize(token) in neighborText
    ]
    missing = [token for token in selected if token not in reconstructed]
    maskedNormalized = _normalize(maskedText)
    leaked = [
        token for token in selected if _normalize(token) in maskedNormalized
    ]
    total = len(selected)
    recall = len(reconstructed) / total if total else 1.0
    leakRate = len(leaked) / total if total else 0.0

    return {
        "maskedTokens": selected,
        "reconstructed": reconstructed,
        "missingTokens": missing,
        "maskedText": maskedText,
        "reconstructionRecall": round(recall, 4),
        "missingPremiseRate": round(1.0 - recall, 4),
        "leakRate": round(leakRate, 4),
    }


def mergePreservesDetails(
    contents: Sequence[str],
    *,
    maskRatio: float = 1.0,
    neighbors: Sequence[str] = (),
) -> Dict[str, Any]:
    """合并前审计：被丢弃变体的 token 能否从保留行/邻接记忆读回。

    保留行按现有策略取最长；对其余变体做全量 token 掩码（`maskRatio=1.0`），
    邻接记忆 = 保留行 + 调用方给的 `neighbors`。任何一个变体有 token 补不回，
    `safe=False`。只读审计，不决定是否合并。
    """
    texts = [str(text) for text in contents if str(text)]
    if not texts:
        return {
            "safe": True, "kept": "", "droppedCount": 0,
            "reconstructionRecall": 1.0, "missingTokens": [],
        }
    keptIndex = max(range(len(texts)), key=lambda index: len(texts[index]))
    kept = texts[keptIndex]
    dropped = [text for index, text in enumerate(texts) if index != keptIndex]
    baseline = [kept, *neighbors]
    missing: List[str] = []
    recalls: List[float] = []
    for text in dropped:
        result = maskAndReconstruct(text, maskRatio, neighbors=baseline)
        recalls.append(float(result["reconstructionRecall"]))
        missing.extend(result["missingTokens"])
    recall = min(recalls) if recalls else 1.0
    return {
        "safe": not missing,
        "kept": kept,
        "droppedCount": len(dropped),
        "reconstructionRecall": round(recall, 4),
        "missingTokens": missing,
    }
