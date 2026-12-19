# -*- coding: utf-8 -*-
"""B4 · cua_sim 三路：同一模拟任务 slow / fast / fast-失败回退 slow。

同一模拟桌面（无 Playwright/无真实输入）：输入 "neurova" 并回车提交。
- slow：逐动作 3 步（type + type + key），2 次确认 + 1 次未核实；
- fast：单锚点批 1 次调用完成 2 步（type + key followup），确认 0 未核实；
- fast-失败回退 slow：fast 批先 suspected_noop 停步，随后 slow 脚本补齐，
  未核实如实记录失败尝试；
断言三路得分不劣化、步骤/调用次数/未核实数可比较，cua_eval 新记录字段齐全。
"""
from __future__ import annotations

import asyncio

import pytest

from neurova.benchmark.cua_eval import CuaTask, runCuaTasks
from neurova.computer_use import action_result as ar
from neurova.computer_use import fast_batch as fb


class _SimDesktop:
    def __init__(self, *, failFast: bool = False):
        self.state = {"field": "", "submitted": False}
        self.calls: list = []
        self.failFast = failFast

    async def execute(self, toolName: str, params: dict) -> dict:
        self.calls.append((toolName, dict(params or {})))
        if toolName == "computer_screenshot":
            return {"success": True, "format": "png", "size_bytes": 1, "frame_id": "f-1"}
        if toolName == "computer_type":
            self.state["field"] += str((params or {}).get("text") or "")
            return {"success": True, "action_result": ar.build(
                "uia", "confirmed", delivery="background", evidence=["value_readback"]
            )}
        if toolName == "computer_key":
            if str((params or {}).get("key") or "") == "enter":
                self.state["submitted"] = True
            return {"success": True, "action_result": ar.build(
                "global_input", "unverifiable", delivery="foreground", retry="reobserve"
            )}
        if toolName == "computer_fast":
            plan = fb.validateFastPlan(
                params, frame_id_checker=lambda s, f: (True, ""),
                sessionKey="s1", maxFollowups=7,
            )
            if self.failFast:
                return {
                    "success": False, "mode": "fast",
                    "mode_reason": "fast_vision_ready",
                    "executed_steps": 1, "batch_effect": "suspected_noop",
                    "completion": "suspected_noop", "stop_reason": "suspected_noop",
                    "stopped_at": 0, "needs_observation": True,
                    "anchor": {"action_result": ar.build(
                        "global_input", "suspected_noop", delivery="foreground",
                        retry="reobserve",
                    )},
                    "followups": [],
                }
            for step in plan.steps():
                if step.action == "type":
                    self.state["field"] += str(step.params.get("text") or "")
                elif step.action == "key" and str(step.params.get("key") or "") == "enter":
                    self.state["submitted"] = True
            return {
                "success": True, "mode": "fast", "mode_reason": "fast_vision_ready",
                "executed_steps": plan.total_steps(),
                "batch_effect": "confirmed", "completion": "confirmed",
                "needs_observation": False, "anchor": {"action_result": ar.build(
                    "uia", "confirmed", delivery="background", evidence=["value_readback"]
                )}, "followups": [],
            }
        return {"success": False, "error": f"unsupported {toolName}"}


def _task() -> CuaTask:
    def check(evidence):
        state = evidence.get("state") or {}
        passed = state.get("field") == "neurova" and state.get("submitted") is True
        return passed, (1.0 if passed else 0.0), {"state": state}

    return CuaTask(
        task_id="sim-type-and-enter",
        instruction="输入 neurova 并回车提交",
        check=check,
        description="三路模拟任务",
    )


async def _slowEpisode(task):
    d = _SimDesktop()
    results = [
        {"tool": "computer_type", "result": await d.execute("computer_type", {"text": "neuro"})},
        {"tool": "computer_type", "result": await d.execute("computer_type", {"text": "va"})},
        {"tool": "computer_key", "result": await d.execute("computer_key", {"key": "enter"})},
    ]
    terminal = await d.execute("computer_screenshot", {})
    return {
        "mode": "slow", "mode_reason": "model_without_tool_use",
        "steps": 3,
        "action_results": results,
        "last_action_tool": "computer_screenshot",
        "terminal": terminal,
        "state": d.state,
        "calls": len(d.calls),
    }


async def _fastEpisode(task):
    d = _SimDesktop()
    params = {
        "anchor": {"action": "type", "text": "neurova"},
        "followups": [{"action": "key", "key": "enter"}],
    }
    result = await d.execute("computer_fast", params)
    terminal = await d.execute("computer_screenshot", {})
    return {
        "action_results": [{"tool": "computer_fast", "result": result}],
        "last_action_tool": "computer_screenshot",
        "terminal": terminal,
        "state": d.state,
        "calls": len(d.calls),
    }


async def _fallbackEpisode(task):
    d = _SimDesktop(failFast=True)
    results = []
    params = {
        "anchor": {"action": "type", "text": "neurova"},
        "followups": [{"action": "key", "key": "enter"}],
    }
    fast = await d.execute("computer_fast", params)
    results.append({"tool": "computer_fast", "result": fast})
    if not fast.get("success"):
        for text in ("neuro", "va"):
            results.append({"tool": "computer_type",
                            "result": await d.execute("computer_type", {"text": text})})
        results.append({"tool": "computer_key",
                        "result": await d.execute("computer_key", {"key": "enter"})})
    terminal = await d.execute("computer_screenshot", {})
    return {
        "mode": "slow", "mode_reason": "fast_failed_fallback_slow",
        "action_results": results,
        "last_action_tool": "computer_screenshot",
        "terminal": terminal,
        "state": d.state,
        "calls": len(d.calls),
    }


def _run(episode) -> dict:
    return runCuaTasks([_task()], episode)


class TestThreeWayModePaths:
    def test_slowPathScoresAndRecordsMetrics(self):
        report = _run(_slowEpisode)
        row = report["per_task"][0]
        assert report["score"] == 1.0
        assert row["mode"] == "slow" and row["mode_reason"] == "model_without_tool_use"
        assert row["steps"] == 3
        assert row["unverified_count"] == 1
        assert report["unverified_total"] == 1

    def test_fastPathScoresAndReducesStepsAndUnverified(self):
        slow = _run(_slowEpisode)["per_task"][0]
        report = _run(_fastEpisode)
        row = report["per_task"][0]
        assert report["score"] == 1.0
        assert row["mode"] == "fast" and row["mode_reason"] == "fast_vision_ready"
        assert row["steps"] == 2
        assert row["unverified_count"] == 0
        assert row["steps"] < slow["steps"], "快批步数不多于慢模"
        assert row["unverified_count"] <= slow["unverified_count"]

    def test_fastFailFallsBackToSlowAndPasses(self):
        slow = _run(_slowEpisode)["per_task"][0]
        report = _run(_fallbackEpisode)
        row = report["per_task"][0]
        assert report["score"] == 1.0, "快批失败回退后仍完成任务，不劣化"
        assert row["mode"] == "slow"
        assert row["mode_reason"] == "fast_failed_fallback_slow"
        assert row["steps"] == 4, "1 步失败 fast + 3 步慢模"
        assert row["unverified_count"] == 2, "失败快批 1 + 慢模 key 1"
        assert row["passed"] is True
        assert slow["unverified_count"] < row["unverified_count"]

    def test_threeWayResultsComparable(self):
        slow, fast, fallback = (
            _run(_slowEpisode)["per_task"][0],
            _run(_fastEpisode)["per_task"][0],
            _run(_fallbackEpisode)["per_task"][0],
        )
        assert {slow["passed"], fast["passed"], fallback["passed"]} == {True}
        assert {slow["mode"], fast["mode"], fallback["mode"]} == {"slow", "fast"}
        for row in (slow, fast, fallback):
            assert {"mode", "mode_reason", "steps", "stopped_at", "latency_ms",
                    "unverified_count"} <= set(row)
