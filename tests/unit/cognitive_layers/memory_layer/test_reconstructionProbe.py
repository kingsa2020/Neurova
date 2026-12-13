# -*- coding: utf-8 -*-
"""M2 掩码重建探针：确定性 token 抽取 + 邻接记忆重建指标（先红后绿）。

红线：掩掉的值不在邻接记忆里时 `reconstructionRecall=0`、`missingPremiseRate=1`；
邻接记忆含该值时 recall=1；掩码后原文不得残留（泄漏）。
"""
from __future__ import annotations

from neurova.cognitive_layers.memory_layer.reconstruction_probe import (
    extractMaskableTokens,
    maskAndReconstruct,
    mergePreservesDetails,
)


def testMaskedBudgetIsMissingFromNeighbor80():
    result = maskAndReconstruct("预算 50万", 1.0, neighbors=["预算 80万"])

    assert result["maskedTokens"] == ["50万"]
    assert result["reconstructed"] == []
    assert result["reconstructionRecall"] == 0.0
    assert result["missingPremiseRate"] == 1.0
    assert result["leakRate"] == 0.0
    assert "50万" not in result["maskedText"]


def testMaskedBudgetIsReconstructableFromNeighbor50():
    result = maskAndReconstruct(
        "预算 50万", 1.0, neighbors=["预算 50万", "预算 80万"]
    )

    assert result["reconstructed"] == ["50万"]
    assert result["reconstructionRecall"] == 1.0
    assert result["missingPremiseRate"] == 0.0


def testZeroMaskRatioIsVacuouslyComplete():
    result = maskAndReconstruct("预算 50万", 0.0, neighbors=[])

    assert result["maskedTokens"] == []
    assert result["reconstructionRecall"] == 1.0
    assert result["missingPremiseRate"] == 0.0


def testPartialReconstructionCountsHalf():
    result = maskAndReconstruct(
        "预算 50万，工期 3天", 1.0, neighbors=["工期 3天"]
    )

    assert set(result["maskedTokens"]) == {"50万", "3天"}
    assert result["reconstructed"] == ["3天"]
    assert result["reconstructionRecall"] == 0.5


def testExtractMaskableTokensIsDeterministic():
    tokens = extractMaskableTokens("预算 50万，工期 3天，版本 v2")

    assert tokens == ["50万", "3天", "2"]


def testMergePreservesDetailsFlagsMissingValue():
    verdict = mergePreservesDetails(["预算 50万", "预算 80万明细"])

    assert verdict["safe"] is False
    assert verdict["reconstructionRecall"] == 0.0
    assert "50万" in verdict["missingTokens"]


def testMergePreservesDetailsAcceptsSubstringVariant():
    verdict = mergePreservesDetails(["预算 50万，工期 3天", "预算 50万"])

    assert verdict["safe"] is True
    assert verdict["reconstructionRecall"] == 1.0


def testMergePreservesDetailsSingletonIsSafe():
    verdict = mergePreservesDetails(["预算 50万"])

    assert verdict["safe"] is True
    assert verdict["droppedCount"] == 0
