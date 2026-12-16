# -*- coding: utf-8 -*-
"""V5/V6 数据缺口：结构化 intent/cost 预测头与 surprise 数据面。"""
from __future__ import annotations

from neurova.agent.prediction_ledger import (
    beginToolPrediction,
    finishToolPrediction,
    loadPredictionRows,
    predictCost,
    predictIntent,
    surpriseProfile,
)
from neurova.core.turn_context import set_turn_user_input


def testIntentHeadUsesTurnUserInputRules():
    read = predictIntent("请帮我读取合同文件")
    write = predictIntent("请创建并保存报告")
    execute = predictIntent("请执行测试命令")
    empty = predictIntent("")

    assert read["state"] == "measured"
    assert read["predictedClass"] == "read"
    assert read["source"] == "turn_user_input"
    assert write["predictedClass"] == "write"
    assert execute["predictedClass"] == "execute"
    assert empty["state"] == "unevidenced"
    assert empty["reason"] == "no_structured_intent_source"


def testCostHeadUsesJournalDurations():
    history = [
        {"tool_name": "run", "created_at": 100.0, "settled_at": 101.5},
        {"tool_name": "run", "created_at": 200.0, "settled_at": 201.0},
        {"tool_name": "run", "created_at": 300.0, "settled_at": 302.0},
    ]

    measured = predictCost("run", history)
    sparse = predictCost("run", history[:2])

    assert measured["state"] == "measured"
    assert measured["slowProbability"] == 0.2
    assert measured["sampleCount"] == 3
    assert measured["thresholdSeconds"] == 10.0
    assert sparse["state"] == "unevidenced"
    assert sparse["slowProbability"] is None


def testSurpriseProfileMeasuresCostAndIntentHead():
    rows = [
        {
            "kind": "prediction", "predictionId": "p1", "toolName": "run",
            "agentId": "default",
            "heads": {
                "cost": {"state": "measured", "slowProbability": 0.2,
                         "thresholdSeconds": 10.0},
                "intent": {"state": "measured", "predictedClass": "read"},
            },
        },
        {
            "kind": "outcome", "predictionId": "p1", "success": True,
            "skipped": False, "error": "", "elapsedMs": 15000,
            "actualIntent": "write",
        },
    ]

    report = surpriseProfile(rows)

    cost = report["categories"]["cost"]
    assert cost["state"] == "measured"
    assert cost["samples"] == 1 and cost["surprises"] == 1
    intent = report["categories"]["intent"]
    assert intent["state"] == "measured"
    assert intent["headSamples"] == 1 and intent["headSurprises"] == 1


def testJournaledPredictionRecordsIntentOutcomeAndElapsed(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_PREDICTIONS", "1")
    ledger = tmp_path / "predictions.jsonl"
    set_turn_user_input("请读取文件")
    try:
        callId = beginToolPrediction(
            "file_read", {"file_path": "a.txt"}, path=ledger, callId="call-intent"
        )
        rows = loadPredictionRows(ledger)
        assert rows[0]["heads"]["intent"]["state"] == "measured"
        assert rows[0]["heads"]["intent"]["predictedClass"] == "read"

        finishToolPrediction(
            callId, {"content": "ok"}, path=ledger,
            toolName="file_read", elapsedMs=1200,
        )
    finally:
        set_turn_user_input(None)

    rows = loadPredictionRows(ledger)
    outcome = rows[1]
    assert outcome["kind"] == "outcome"
    assert outcome["actualIntent"] == "read"
    assert outcome["elapsedMs"] == 1200
