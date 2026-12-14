# -*- coding: utf-8 -*-
"""PHL-P0 selfPerf：从运行台账历史算成功概率；无数据不猜 0.5。"""
from __future__ import annotations

from neurova.agent.prediction_ledger import predictSelfPerf


def testNoRunHistoryIsUnevidenced():
    prediction = predictSelfPerf([])

    assert prediction["successProbability"] is None
    assert prediction["sampleCount"] == 0
    assert prediction["confidence"] == "unevidenced"


def testCompletedRunsRaiseSuccessProbability():
    history = [
        {"status": "completed"},
        {"status": "completed"},
        {"status": "completed"},
        {"status": "completed"},
        {"status": "failed"},
    ]

    prediction = predictSelfPerf(history)

    # Beta(1,1) 后验均值 = (1+4)/(2+5)
    assert prediction["successProbability"] == 0.7143
    assert prediction["sampleCount"] == 5
    assert prediction["confidence"] == "measured"


def testNonTerminalStatusesAreNotCounted():
    history = [
        {"status": "running"},
        {"status": "queued"},
        {"status": "cancelled"},
    ]

    prediction = predictSelfPerf(history)

    assert prediction["sampleCount"] == 0
    assert prediction["confidence"] == "unevidenced"
