# -*- coding: utf-8 -*-
"""V6 P4 诊断：工具账本 → 逻辑回归 trace predictor（只读，不接门控）。"""
from __future__ import annotations

from neurova.agent.learned_trace_predictor import learnedTraceReport


def _history(count=40):
    rows = []
    for index in range(count):
        # 让 prior failure streak 有信号：连续两次失败后 next 多为成功，反之多为失败。
        status = "failed" if index % 4 in (1, 2) else "succeeded"
        rows.append({"tool_name": "run_code", "status": status,
                     "created_at": float(index)})
    return rows


def testLearnedTraceReportFitsTimeSplitAndReportsMetrics():
    report = learnedTraceReport(_history())

    assert report["state"] == "measured"
    assert report["sampleCount"] == 40
    assert report["trainCount"] + report["testCount"] == 40
    assert len(report["coefficients"]) == len(report["features"])
    assert report["predictor"]["brier_state"] == "measured"
    assert report["baseline"]["brier_state"] == "measured"


def testLearnedTraceReportHonestWhenTooSparse():
    report = learnedTraceReport(_history(5))

    assert report["state"] == "unevidenced"
    assert report["sampleCount"] == 5
    assert report["reason"] == "insufficient_samples"
