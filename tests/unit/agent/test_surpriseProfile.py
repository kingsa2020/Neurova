# -*- coding: utf-8 -*-
"""V6 P3 数据面：结算账 → 结构化 surprise 分类（只读，不自动改策略）。"""
from __future__ import annotations

from neurova.agent.prediction_ledger import surpriseProfile


def _prediction(pid, tool, heads):
    return {"kind": "prediction", "predictionId": pid,
            "toolName": tool, "heads": heads, "agentId": "default"}


def _outcome(pid, *, success=None, skipped=False, error=""):
    return {"kind": "outcome", "predictionId": pid, "success": success,
            "skipped": skipped, "error": error}


def testSurpriseProfileClassifiesToolAndIntentErrors():
    rows = [
        _prediction("p1", "run_code",
                    {"toolOutcome": {"successProbability": 0.2}}),
        _outcome("p1", success=True),
        _prediction("p2", "run_code",
                    {"toolOutcome": {"successProbability": 0.8}}),
        _outcome("p2", success=True),
        _prediction("p3", "file_read",
                    {"missingInfo": {"state": "missing", "missing": ["file_path"]}}),
        _outcome("p3", success=True),
        _prediction("p4", "file_read",
                    {"missingInfo": {"state": "complete", "missing": []}}),
        _outcome("p4", success=False, error="missing required parameter file_path"),
        _prediction("p5", "send_email",
                    {"failure": {"likelyClass": "timeout"}}),
        _outcome("p5", success=False, error="timeout after 5s"),
        _prediction("p6", "send_email",
                    {"failure": {"likelyClass": "permission"}}),
        _outcome("p6", success=False, error="network unreachable"),
    ]

    report = surpriseProfile(rows)

    assert report["pairCount"] == 6
    tool = report["categories"]["tool"]
    assert tool["state"] == "measured"
    assert tool["outcomeSurprises"] == 1   # p1
    assert tool["failureSurprises"] == 1   # p6
    intent = report["categories"]["intent"]
    assert intent["state"] == "measured"
    assert intent["overAsk"] == 1          # p3
    assert intent["underAsk"] == 1         # p4


def testSurpriseProfileKeepsUnsupportedCategoriesUnevidenced():
    report = surpriseProfile([])

    assert report["pairCount"] == 0
    for category in ("factual", "temporal", "causal", "cost"):
        assert report["categories"][category]["state"] == "unevidenced"
    assert report["categories"]["tool"]["state"] == "unevidenced"
    assert report["categories"]["intent"]["state"] == "unevidenced"
    assert report["readonly"] is True
