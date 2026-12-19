# -*- coding: utf-8 -*-
"""A2 · 快慢双模工具面自适应可见性（mode_exposure）。

覆盖：
- fast eligible 时工具面含 computer_fast；slow 时移除且慢模工具全在；
- 模式切换即时生效（同一管线连续两次调用）；
- tool_search 压缩开启时 fast 入口纳入直连集，不被目录压缩吞掉；
- 慢模直调 computer_fast 返回结构化拒绝（防绕过工具面）；
- 真实 orchestrator.build_tools_for_llm 管道（聚合→lifecycle→member→modeGate→visibility→compaction）。
"""
from __future__ import annotations

import asyncio

import pytest

from neurova.computer_use import mode_exposure
from neurova.computer_use import mode_resolver as mr


def _tool(name, desc="d"):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }


def _decision(mode: str):
    if mode == "fast":
        return mr.ComputerUseModeDecision(
            mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
            fast_actions=("click", "click_element", "type", "key", "wait"),
            max_followups=7, allow_coords=True,
        )
    return mr.ComputerUseModeDecision(
        mode="slow", eligible=False, reason="model_without_tool_use",
        requested="auto",
    )


class TestComputerModeGate:
    def test_fastEligibleKeepsFastAndSlowTools(self):
        tools = [_tool("computer_fast"), _tool("computer_click"), _tool("computer_screenshot")]
        out = mode_exposure.applyComputerModeGate(tools, decision=_decision("fast"))
        names = [t["function"]["name"] for t in out]
        assert names == ["computer_fast", "computer_click", "computer_screenshot"]

    def test_slowRemovesOnlyFastTool(self):
        tools = [_tool("computer_fast"), _tool("computer_click"), _tool("computer_screenshot")]
        out = mode_exposure.applyComputerModeGate(tools, decision=_decision("slow"))
        names = [t["function"]["name"] for t in out]
        assert "computer_fast" not in names
        assert names == ["computer_click", "computer_screenshot"]

    def test_emptyOrNoneSafe(self):
        assert mode_exposure.applyComputerModeGate(None, decision=_decision("slow")) is None
        assert mode_exposure.applyComputerModeGate([], decision=_decision("slow")) == []

    def test_modeSwitchTakesEffectImmediately(self):
        tools = [_tool("computer_fast"), _tool("computer_screenshot")]
        namesSlow = [t["function"]["name"] for t in mode_exposure.applyComputerModeGate(tools, decision=_decision("slow"))]
        namesFast = [t["function"]["name"] for t in mode_exposure.applyComputerModeGate(tools, decision=_decision("fast"))]
        namesSlowAgain = [t["function"]["name"] for t in mode_exposure.applyComputerModeGate(tools, decision=_decision("slow"))]
        assert "computer_fast" not in namesSlow
        assert "computer_fast" in namesFast
        assert "computer_fast" not in namesSlowAgain


class TestFastExecutionRefusal:
    def test_eligibleAllowsExecution(self):
        assert mode_exposure.fastExecutionRefusal(decision=_decision("fast")) is None

    def test_slowReturnsStructuredRefusalWithActionResult(self):
        refusal = mode_exposure.fastExecutionRefusal(decision=_decision("slow"))
        assert refusal is not None
        assert refusal["success"] is False
        assert refusal["code"] == "unsupported_method"
        assert refusal["action_result"]["effect"] == "refused"
        assert refusal["action_result"]["refusal_code"] == "unsupported_method"
        assert refusal["action_result"]["retry"] == "never"
        assert refusal["mode_reason"] == "model_without_tool_use"


class TestDirectToolsForToolSearch:
    def test_fastEligibleAddsDirectTool(self):
        assert mode_exposure.modeDirectTools(decision=_decision("fast")) == ("computer_fast",)

    def test_slowAddsNothing(self):
        assert mode_exposure.modeDirectTools(decision=_decision("slow")) == ()

    def test_compactionKeepsFastDirectWhenEnabled(self, monkeypatch):
        from neurova.context import tool_search
        from neurova.context.orchestrator import ContextOrchestrator

        monkeypatch.setenv("NEUROVA_TOOL_SEARCH", "1")
        monkeypatch.setattr(mode_resolver_module(), "resolveComputerUseMode",
                            lambda **kw: _decision("fast"))
        orch = ContextOrchestrator.__new__(ContextOrchestrator)
        orch._agent = object()
        tools = [_tool("computer_fast")] + [_tool(f"zz_hidden_{i}") for i in range(45)]
        out = orch._apply_tool_search_compaction(tools)
        assert out is not None
        visible = {t["function"]["name"] for t in out}
        assert "computer_fast" in visible
        assert all(e["name"] != "computer_fast" for e in tool_search.get_active_catalog())

    def test_compactionHidesFastWhenSlow(self, monkeypatch):
        from neurova.context import tool_search
        from neurova.context.orchestrator import ContextOrchestrator

        monkeypatch.setenv("NEUROVA_TOOL_SEARCH", "1")
        monkeypatch.setattr(mode_resolver_module(), "resolveComputerUseMode",
                            lambda **kw: _decision("slow"))
        orch = ContextOrchestrator.__new__(ContextOrchestrator)
        orch._agent = object()
        tools = [_tool("computer_fast")] + [_tool(f"zz_hidden_{i}") for i in range(45)]
        out = orch._apply_tool_search_compaction(tools)
        assert out is not None
        visible = {t["function"]["name"] for t in out}
        assert "computer_fast" not in visible
        assert any(e["name"] == "computer_fast" for e in tool_search.get_active_catalog())


def mode_resolver_module():
    return mr


class TestOrchestratorPipeline:
    def _orch(self):
        from neurova.context.orchestrator import ContextOrchestrator

        orch = ContextOrchestrator.__new__(ContextOrchestrator)
        orch._agent = type("A", (), {
            "evolution": None,
            "config": type("C", (), {"agent_id": "a1", "user_id": "u1"})(),
        })()
        return orch

    def test_buildToolsForLlmHidesFastWhenSlow(self, monkeypatch):
        from neurova.context import orchestrator as facade

        async def _fake(self):
            return [_tool("computer_fast"), _tool("computer_click")]

        monkeypatch.setattr(facade, "_build_tools_for_llm", _fake)
        monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: _decision("slow"))
        orch = self._orch()
        tools = asyncio.run(orch.build_tools_for_llm())
        names = [t["function"]["name"] for t in tools]
        assert names == ["computer_click"]

    def test_buildToolsForLlmShowsFastWhenEligible(self, monkeypatch):
        from neurova.context import orchestrator as facade

        async def _fake(self):
            return [_tool("computer_fast"), _tool("computer_click")]

        monkeypatch.setattr(facade, "_build_tools_for_llm", _fake)
        monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: _decision("fast"))
        orch = self._orch()
        tools = asyncio.run(orch.build_tools_for_llm())
        names = [t["function"]["name"] for t in tools]
        assert names == ["computer_fast", "computer_click"]

    def test_modeGateRunsInsideTransportPipelineMethod(self, monkeypatch):
        from neurova.context.orchestrator import ContextOrchestrator

        orch = ContextOrchestrator.__new__(ContextOrchestrator)
        monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: _decision("slow"))
        out = orch._apply_computer_mode_gate([_tool("computer_fast"), _tool("computer_click")])
        assert [t["function"]["name"] for t in out] == ["computer_click"]
