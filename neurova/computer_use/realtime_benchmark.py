# -*- coding: utf-8 -*-
"""实时回路 vs 回合式任务基准夹具（延迟/任务指标同表口径）。

- `runTurnBasedBenchmark`：经既有 `ToolExecutor` 顺序执行动作步骤（回合式基线），
  可注入每步模型延迟; 记录首动作时延、总耗时、动作时延 p50/p95 与完成率；
- `runRealtimeBenchmark`：驱动 `RealtimeSession` + provider 泵送（实时回路），
  从会话事件统计首动作/总耗时/动作完成数，并附 SLO 与帧流读数；
- `compareBenchmarkReports`：同口径对比（speedup 安全除零、任务完成一致性）。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, List, Optional

__all__ = [
    "runTurnBasedBenchmark",
    "runRealtimeBenchmark",
    "compareBenchmarkReports",
    "summarizeSamples",
]


def summarizeSamples(values: List[float]) -> Dict[str, Any]:
    clean = sorted(float(v) for v in values if isinstance(v, (int, float)) and v >= 0)
    if not clean:
        return {"count": 0, "p50": 0.0, "p95": 0.0, "max": 0.0, "latest": 0.0}

    def _pct(pct: float) -> float:
        idx = int(round((pct / 100.0) * (len(clean) - 1)))
        idx = max(0, min(len(clean) - 1, idx))
        return clean[idx]

    return {
        "count": len(clean),
        "p50": round(_pct(50), 3),
        "p95": round(_pct(95), 3),
        "max": round(clean[-1], 3),
        "latest": round(float(values[-1]) if values else 0.0, 3),
    }


def _stepTuple(step: Any) -> tuple:
    if isinstance(step, dict):
        return str(step.get("tool") or ""), dict(step.get("params") or {})
    if isinstance(step, (list, tuple)) and len(step) >= 2:
        return str(step[0] or ""), dict(step[1] or {})
    raise ValueError("step 必须是 {tool, params} 或 (tool, params)")


def _successFlag(result: Any) -> bool:
    if isinstance(result, dict):
        return bool(result.get("success"))
    return False


async def runTurnBasedBenchmark(
    executor: Any,
    steps: List[Any],
    *,
    modelLatencyMs: float = 0.0,
    name: str = "turn_based",
    clock: Callable[[], float] = time.perf_counter,
) -> Dict[str, Any]:
    """回合式任务基线：每步模型延迟（可配）+ 既有 ToolExecutor.execute。"""
    normalized = [_stepTuple(step) for step in (steps or [])]
    startedAt = float(clock())
    latency = max(0.0, float(modelLatencyMs or 0.0)) / 1000.0
    firstActionAt: Optional[float] = None
    actionLatencies: List[float] = []
    completed = 0
    for tool, params in normalized:
        if latency > 0:
            await asyncio.sleep(latency)
        stepStart = float(clock())
        if firstActionAt is None:
            firstActionAt = stepStart
        try:
            result = await executor.execute(tool, params)
        except Exception as exc:  # noqa: BLE001 - 异常按失败结案（不吞）
            result = {"success": False, "error": f"{type(exc).__name__}: {exc}"}
        actionLatencies.append(max(0.0, (float(clock()) - stepStart) * 1000.0))
        if _successFlag(result):
            completed += 1
    finishedAt = float(clock())
    total = len(normalized)
    return {
        "mode": "turn_based",
        "name": str(name),
        "actions_total": total,
        "actions_completed": completed,
        "task_completed": bool(total > 0 and completed == total),
        "first_action_ms": round(
            max(0.0, (firstActionAt - startedAt) * 1000.0) if firstActionAt is not None else 0.0, 3
        ),
        "total_ms": round(max(0.0, (finishedAt - startedAt) * 1000.0), 3),
        "action_latency_ms": summarizeSamples(actionLatencies),
        "model_latency_ms_per_step": round(max(0.0, float(modelLatencyMs or 0.0)), 3),
    }


async def runRealtimeBenchmark(
    runtime: Any,
    *,
    promptText: str,
    expectedActions: int = 1,
    timeoutSeconds: float = 10.0,
    pumpInterval: float = 0.01,
    name: str = "realtime",
    clock: Callable[[], float] = time.perf_counter,
) -> Dict[str, Any]:
    """实时回路任务基准：经会话文本输入 + provider 泵送 + 真实动作派发。"""
    session = getattr(runtime, "session", runtime)
    status = session.status() if hasattr(session, "status") else {}
    if status.get("state") == "idle":
        starter = getattr(runtime, "start", None)
        if callable(starter):
            starter()
        else:
            session.start()
    framesBefore = {}
    audioBefore = {}
    try:
        statusBefore = runtime.status() if hasattr(runtime, "status") else {}
        framesBefore = dict(statusBefore.get("frames") or {})
        audioBefore = dict(statusBefore.get("audio") or {})
    except Exception:  # noqa: BLE001 - 读数缺失不影响基准
        pass

    actionEvents: List[Dict[str, Any]] = []
    startEvents: List[Dict[str, Any]] = []

    def sink(event: Dict[str, Any]) -> None:
        if event.get("kind") == "action_started":
            startEvents.append({"at": float(clock()), "tool": str((event.get("payload") or {}).get("tool") or "")})
            return
        if event.get("kind") == "action" and (event.get("payload") or {}).get("dispatched"):
            actionEvents.append({
                "at": float(clock()),
                "success": bool((event.get("payload") or {}).get("success")),
                "tool": str((event.get("payload") or {}).get("tool") or ""),
            })

    unbind = session.bindEventSink(sink)
    startedAt = float(clock())
    try:
        accepted = session.submitText(promptText)
        if isinstance(accepted, dict) and accepted.get("accepted") is False:
            return {
                "mode": "realtime",
                "name": str(name),
                "actions_total": int(expectedActions),
                "actions_completed": 0,
                "task_completed": False,
                "first_action_ms": 0.0,
                "total_ms": 0.0,
                "action_latency_ms": summarizeSamples([]),
                "error": str(accepted.get("reason") or "submit_text_rejected"),
                "slo": session.slo().summary() if hasattr(session, "slo") else {},
            }
        deadline = startedAt + max(0.1, float(timeoutSeconds or 10.0))
        while float(clock()) < deadline:
            if hasattr(session, "step"):
                await session.step()
            if len(actionEvents) >= int(expectedActions):
                break
            await asyncio.sleep(max(0.0, float(pumpInterval or 0.01)))
    finally:
        try:
            unbind()
        except Exception:  # noqa: BLE001
            pass
    finishedAt = float(clock())
    dispatched = len(actionEvents)
    firstActionAt = (
        startEvents[0]["at"] if startEvents
        else (actionEvents[0]["at"] if actionEvents else None)
    )
    taskCompleted = bool(
        dispatched >= int(expectedActions)
        and all(ev.get("success") for ev in actionEvents[: int(expectedActions)])
    )
    latencies: List[float] = []
    if actionEvents:
        if startEvents:
            latencies = [
                max(0.0, (actionEvents[i]["at"] - startEvents[i]["at"]) * 1000.0)
                for i in range(min(len(actionEvents), len(startEvents)))
            ]
        else:
            latencies = [
                (actionEvents[0]["at"] - startedAt) * 1000.0
            ] + [
                (actionEvents[i]["at"] - actionEvents[i - 1]["at"]) * 1000.0
                for i in range(1, len(actionEvents))
            ]
    report: Dict[str, Any] = {
        "mode": "realtime",
        "name": str(name),
        "actions_total": int(expectedActions),
        "actions_completed": dispatched,
        "task_completed": taskCompleted,
        "first_action_ms": round(
            max(0.0, (firstActionAt - startedAt) * 1000.0) if firstActionAt is not None else 0.0, 3
        ),
        "total_ms": round(max(0.0, (finishedAt - startedAt) * 1000.0), 3),
        "action_latency_ms": summarizeSamples(latencies),
        "slo": session.slo().summary() if hasattr(session, "slo") else {},
    }
    try:
        statusAfter = runtime.status() if hasattr(runtime, "status") else {}
        framesAfter = dict(statusAfter.get("frames") or {})
        audioAfter = dict(statusAfter.get("audio") or {})
        if framesAfter:
            report["frames"] = {
                "captured": int(framesAfter.get("frames_captured", 0)),
                "delivered": int(framesAfter.get("frames_delivered", 0)),
                "dropped": int(framesAfter.get("frames_dropped", 0)),
                "max_gap_ms": float(framesAfter.get("max_gap_ms", 0.0) or 0.0),
                "delta_delivered": int(framesAfter.get("frames_delivered", 0))
                - int(framesBefore.get("frames_delivered", 0)),
            }
        if audioAfter:
            report["audio"] = {
                "chunks": int(audioAfter.get("chunks", 0)),
                "max_gap_ms": float(audioAfter.get("max_gap_ms", 0.0) or 0.0),
                "delta_chunks": int(audioAfter.get("chunks", 0))
                - int(audioBefore.get("chunks", 0)),
            }
    except Exception:  # noqa: BLE001
        pass
    return report


def compareBenchmarkReports(
    turnReport: Dict[str, Any], realtimeReport: Dict[str, Any]
) -> Dict[str, Any]:
    """同口径对比：耗时加速比（安全除零）+ 任务完成一致性。"""
    def _ratio(a: Any, b: Any) -> Optional[float]:
        try:
            first = float(a)
            second = float(b)
        except (TypeError, ValueError):
            return None
        if first <= 0 or second <= 0:
            return None
        if first <= 0.01 or second <= 0.01:
            return None
        return round(first / second, 3)

    return {
        "total_speedup": _ratio(turnReport.get("total_ms"), realtimeReport.get("total_ms")),
        "first_action_speedup": _ratio(
            turnReport.get("first_action_ms"), realtimeReport.get("first_action_ms")
        ),
        "task_completion_parity": bool(
            bool(turnReport.get("task_completed")) == bool(realtimeReport.get("task_completed"))
        ),
        "turn_completed": int(turnReport.get("actions_completed") or 0),
        "realtime_completed": int(realtimeReport.get("actions_completed") or 0),
    }
