# -*- coding: utf-8 -*-
"""PHL-P1 决策门：工具历史失败概率高且置信已测时才拦；无数据走旧门控。"""
from __future__ import annotations

from neurova.agent.gates import StopAction
from neurova.agent.prediction_gate import (
    PredictionGate,
    buildPredictionGate,
    predictionGateMode,
)


def _history(statuses):
    return [
        {"tool_name": "run_code", "status": status, "created_at": float(index)}
        for index, status in enumerate(statuses)
    ]


def testModeDefaultsShadow(monkeypatch):
    monkeypatch.delenv("NEUROVA_PHL_GATES", raising=False)
    assert predictionGateMode() == "shadow"
    assert buildPredictionGate() is not None


def testOnModeInterruptsHighFailureProbability(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(historyProvider=lambda: _history(
        ["failed", "failed", "failed", "failed", "succeeded"]
    ))

    decision = gate.check({})

    assert decision.action == StopAction.INTERRUPT_AND_CONTINUE
    assert decision.gate_name == "phl_prediction"
    assert "run_code" in decision.reason
    assert decision.continuation_prompt


def testHighSuccessProbabilityPasses(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(historyProvider=lambda: _history(
        ["succeeded"] * 5
    ))

    assert gate.check({}).action == StopAction.BYPASS


def testSparseHistoryPasses(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(historyProvider=lambda: _history(
        ["failed", "failed"]
    ))

    assert gate.check({}).action == StopAction.BYPASS


def testShadowNeverInterrupts(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "shadow")
    gate = PredictionGate(historyProvider=lambda: _history(
        ["failed", "failed", "failed", "failed", "succeeded"]
    ))

    assert buildPredictionGate() is not None
    assert gate.check({}).action == StopAction.BYPASS


def testNoHistoryPasses(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(historyProvider=lambda: [])

    assert gate.check({}).action == StopAction.BYPASS


def testOnModeMissingInfoInterrupts(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(historyProvider=lambda: [])

    decision = gate.check({
        "tool_calls": [{"function": {"name": "file_read", "arguments": "{}"}}],
    })

    assert decision.action == StopAction.INTERRUPT_AND_CONTINUE
    assert "file_path" in decision.reason


def testShadowMissingInfoBypasses(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "shadow")
    gate = PredictionGate(historyProvider=lambda: [])

    decision = gate.check({
        "tool_calls": [{"function": {"name": "file_read", "arguments": "{}"}}],
    })

    assert decision.action == StopAction.BYPASS


def testCompleteMissingInfoFallsThroughToOldGate(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(historyProvider=lambda: [])

    decision = gate.check({
        "tool_calls": [{
            "function": {"name": "file_read", "arguments": '{"file_path": "a.txt"}'},
        }],
    })

    assert decision.action == StopAction.BYPASS


def testOnModeSideEffectPolicyInterruptsWriteScope(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(
        historyProvider=lambda: [],
        sideEffectPolicy={"denyWriteScopes": ["shared"]},
    )

    decision = gate.check({
        "tool_calls": [{"function": {"name": "file_write", "arguments": '{"file_path": "a", "content": "x"}'}}],
    })

    assert decision.action == StopAction.INTERRUPT_AND_CONTINUE
    assert "shared" in decision.reason


def testSideEffectPolicyLetsReadOnlyThrough(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(
        historyProvider=lambda: [],
        sideEffectPolicy={"denyWriteScopes": ["shared"]},
    )

    decision = gate.check({
        "tool_calls": [{"function": {"name": "file_read", "arguments": '{"file_path": "a"}'}}],
    })

    assert decision.action == StopAction.BYPASS


def testNoSideEffectPolicyKeepsLegacy(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    gate = PredictionGate(historyProvider=lambda: [], sideEffectPolicy={})

    decision = gate.check({
        "tool_calls": [{"function": {"name": "file_write", "arguments": '{"file_path": "a", "content": "x"}'}}],
    })

    assert decision.action == StopAction.BYPASS


def testProductionAssemblyIncludesGateWhenOn(monkeypatch):
    from unittest.mock import MagicMock

    from neurova.agent.loops.openai_loop import OpenAILoop

    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    agent = MagicMock()
    agent.config.name = "probe-agent"
    agent.config.agent_id = "probe-agent-id"
    agent.llm_client = MagicMock()

    names = [getattr(gate, "name", "") for gate in OpenAILoop(agent)._buildGateRunner().gates]

    assert "phl_prediction" in names


def testDeclaredLoopGatesDoNotBypassPHL(monkeypatch):
    """声明式 `loop_gates_spec` 只替换基础门集合，不得把独立 PHL 门一起绕过。"""
    from unittest.mock import MagicMock

    from neurova.agent.loops.openai_loop import OpenAILoop
    from neurova.core import app_settings

    monkeypatch.setenv("NEUROVA_PHL_GATES", "shadow")
    monkeypatch.setattr(
        app_settings,
        "get_advanced_settings",
        lambda: {"loop_gates_spec": [{"kind": "iteration", "max_rounds": 2}]},
    )
    agent = MagicMock()
    agent.config.name = "probe-agent"
    agent.config.agent_id = "probe-agent-id"
    agent.llm_client = MagicMock()

    names = [getattr(gate, "name", "") for gate in OpenAILoop(agent)._buildGateRunner().gates]

    assert "phl_prediction" in names


def testProductionAssemblyOmitsGateWhenOff(monkeypatch):
    from unittest.mock import MagicMock

    from neurova.agent.loops.openai_loop import OpenAILoop

    monkeypatch.setenv("NEUROVA_PHL_GATES", "off")
    agent = MagicMock()
    agent.config.name = "probe-agent"
    agent.config.agent_id = "probe-agent-id"
    agent.llm_client = MagicMock()

    names = [getattr(gate, "name", "") for gate in OpenAILoop(agent)._buildGateRunner().gates]

    assert "phl_prediction" not in names


def testShadowRecordsWouldInterruptDecision(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "shadow")
    recorded = []
    gate = PredictionGate(
        historyProvider=lambda: _history(
            ["failed", "failed", "failed", "failed", "succeeded"]),
        decisionRecorder=recorded.append,
    )

    decision = gate.check({})

    assert decision.action == StopAction.BYPASS
    assert len(recorded) == 1
    assert recorded[0]["mode"] == "shadow"
    assert recorded[0]["outcome"] == "would_interrupt"
    assert "run_code" in recorded[0]["scenario"]


def testOnRecordsActualInterruptDecision(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "on")
    recorded = []
    gate = PredictionGate(
        historyProvider=lambda: _history(
            ["failed", "failed", "failed", "failed", "succeeded"]),
        decisionRecorder=recorded.append,
    )

    decision = gate.check({})

    assert decision.action == StopAction.INTERRUPT_AND_CONTINUE
    assert len(recorded) == 1
    assert recorded[0]["mode"] == "on"
    assert recorded[0]["outcome"] == "interrupt"


def testShadowRecordsMissingInfoWouldInterrupt(monkeypatch):
    monkeypatch.setenv("NEUROVA_PHL_GATES", "shadow")
    recorded = []
    gate = PredictionGate(
        historyProvider=lambda: [], decisionRecorder=recorded.append)

    decision = gate.check({"tool_calls": [{
        "function": {"name": "file_read", "arguments": "{}"}
    }]})

    assert decision.action == StopAction.BYPASS
    assert len(recorded) == 1
    assert recorded[0]["outcome"] == "would_interrupt"
    assert "file_read" in recorded[0]["scenario"]


def testDecisionLedgerRecorderWritesReadableRow(monkeypatch, tmp_path):
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger
    from neurova.agent.prediction_gate import _decisionLedgerRecorder

    store = KnowledgeFactStore(str(tmp_path / "decisions.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store)

    recorder = _decisionLedgerRecorder("agent-x", "tenant-y")
    recorder({
        "mode": "shadow", "outcome": "would_interrupt",
        "scenario": "run_code", "reasoning": "高失败概率",
        "confidence": 0.2, "sessionId": "s1",
    })

    rows = DecisionLedger(store).list(tenantId="tenant-y")
    assert len(rows) == 1
    assert rows[0]["category"] == "phl_gate"
    assert rows[0]["outcome"] == "would_interrupt"
    assert rows[0]["agent_id"] == "agent-x"
    store.close()
