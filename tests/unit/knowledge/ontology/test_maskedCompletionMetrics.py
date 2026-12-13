# -*- coding: utf-8 -*-
"""O1 掩码补全指标：先红后绿。

口径（文档 §4.2）：
- exactRecall：一个 case 的期望答案全部被重建；
- partialRecall：重建出部分但不是全部期望答案；
- missingPremiseRate：case 明确报缺前提（或没有任何可推导来源）；
- leakRate：掩码事实仍能从输入/掩码外直接读到；
- reliability：同一 case 重复运行的结果一致率。
"""
from __future__ import annotations

from neurova.benchmark.ontology_completion import reliabilityOf, summarizeCompletion


def testSummarizeCompletionCountsExactPartialMissingAndLeak():
    cases = [
        {"expected": ["a", "b"], "derived": ["a", "b"], "missingPremise": False, "leaked": False},
        {"expected": ["a", "b"], "derived": ["a"], "missingPremise": False, "leaked": False},
        {"expected": ["a", "b"], "derived": [], "missingPremise": True, "leaked": False},
        {"expected": ["c"], "derived": [], "missingPremise": False, "leaked": True},
    ]

    report = summarizeCompletion(cases)

    assert report["caseCount"] == 4
    assert report["exactRecall"] == 0.25
    assert report["partialRecall"] == 0.25
    assert report["missingPremiseRate"] == 0.25
    assert report["leakRate"] == 0.25


def testSummarizeCompletionEmptyIsHonestZero():
    report = summarizeCompletion([])

    assert report["caseCount"] == 0
    assert report["exactRecall"] == 0.0
    assert report["partialRecall"] == 0.0
    assert report["missingPremiseRate"] == 0.0
    assert report["leakRate"] == 0.0


def testDerivedSupersetStillCountsExact():
    report = summarizeCompletion(
        [
            {
                "expected": ["a"],
                "derived": ["a", "extra"],
                "missingPremise": False,
                "leaked": False,
            }
        ]
    )

    assert report["exactRecall"] == 1.0
    assert report["partialRecall"] == 0.0


def testEmptyExpectedDoesNotCountPartial():
    report = summarizeCompletion(
        [
            {
                "expected": [],
                "derived": ["extra"],
                "missingPremise": False,
                "leaked": False,
            }
        ]
    )

    assert report["exactRecall"] == 0.0
    assert report["partialRecall"] == 0.0


def testReliabilityOfRepeatedRuns():
    runs = [["a", "b"], ["b", "a"], ["a"], ["a", "b"]]

    # 集合相等即一致：前两轮与第四轮同集合(a,b)，第三轮只有 a → 3/4。
    assert reliabilityOf(runs) == 0.75
    assert reliabilityOf([["a"], ["a"]]) == 1.0
    assert reliabilityOf([]) == 0.0
