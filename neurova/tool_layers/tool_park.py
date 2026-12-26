# -*- coding: utf-8 -*-
"""长命令 park 结果与后台观察者状态。"""
import asyncio
import json
import os
import sys
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from neurova.core.data_root import dataPath
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "TOOL_PARK_MAX_S", "TOOL_PARK_SOFT_TIMEOUT_S", "TOOL_PARK_TOOLS",
    "parkMaxSeconds", "parkResultSnapshot", "parkSoftTimeoutSeconds",
    "recordParkResult", "toolParkEnabled", "ToolParkMixin",
]


# ════════════════════════════════════════════════════════════════
# U8 长命令 park + 迟交回灌（D-T2 已拍板：REST 轮询；WS 推送/webhook 不做）
# ════════════════════════════════════════════════════════════════
# ssh/exec 类命令超过 soft 阈值（默认 45s，可配）→ 不判失败，转后台继续
# 执行并返回 park 信封 {parked, park_id, poll_after}；结果落 tool_park_results
# （进程内 + 落盘），调用方可凭 park_id 经 GET /v1/tools/park/{park_id}
# 幂等取回完整结果。上限对齐 800s（与 U7 超时钳制上界同源），超上限诚实失败。

#: park 软阈值（秒）：可执行类命令超过它即转 park（env NEUROVA_TOOL_PARK_SOFT_S）。
TOOL_PARK_SOFT_TIMEOUT_S = 45.0
#: park 上限（秒）：超上限诚实失败并清算后台任务（env NEUROVA_TOOL_PARK_MAX_S，
#: 钳制 ≤800，与工具超时钳制上界 800000ms 对齐）。
TOOL_PARK_MAX_S = 800.0
#: park 覆盖的 ssh/exec 类工具面。
TOOL_PARK_TOOLS = frozenset({"computer_ssh_exec", "exec_command", "computer_shell"})

#: park 结果表（park_id → entry）。进程内为主存，落盘为迟交回灌的持久副本；
#: 有界（淘汰最旧），防无上限堆积。
_parkResults: Dict[str, Dict[str, Any]] = {}
_parkLock = threading.RLock()
_TOOL_PARK_MAX_ENTRIES = 256
#: park 后台观察者的强引用表（A-20：事件循环对 Task 只持弱引用，
#: 裸 ensure_future 的观察者可能被 GC 静默吞掉——迟交回灌永不发生）。
_parkWatchers: Dict[str, "asyncio.Task"] = {}


def _implementationParkSymbol(name: str):
    local = globals()[name]
    implementation = sys.modules.get("neurova.tool_layers.tool_executor_impl")
    replacement = getattr(implementation, name, local) if implementation else local
    return local if replacement is local else replacement


def parkSoftTimeoutSeconds() -> float:
    """park 软阈值（秒）：env NEUROVA_TOOL_PARK_SOFT_S 可配，钳进 [5, park 上限]。"""
    raw = os.environ.get("NEUROVA_TOOL_PARK_SOFT_S")
    try:
        value = float(raw) if raw else TOOL_PARK_SOFT_TIMEOUT_S
    except (TypeError, ValueError):
        value = TOOL_PARK_SOFT_TIMEOUT_S
    return max(5.0, min(value, TOOL_PARK_MAX_S))


def parkMaxSeconds() -> float:
    """park 上限（秒）：对齐 800s；env NEUROVA_TOOL_PARK_MAX_S 只能调小不能调大。"""
    raw = os.environ.get("NEUROVA_TOOL_PARK_MAX_S")
    try:
        value = float(raw) if raw else TOOL_PARK_MAX_S
    except (TypeError, ValueError):
        value = TOOL_PARK_MAX_S
    return max(5.0, min(value, TOOL_PARK_MAX_S))


def toolParkEnabled() -> bool:
    """park 开关：env NEUROVA_TOOL_PARK_DISABLE=1 关闭（回退既有超时行为）。"""
    return os.environ.get("NEUROVA_TOOL_PARK_DISABLE", "").strip().lower() not in (
        "1", "true", "yes", "on")


def _parkStorePath(parkId: str):
    """park 结果落盘路径：数据根 tool_park_results/<park_id>.json。"""
    return dataPath("tool_park_results", f"{parkId}.json")


def _persistParkEntry(parkId: str, entry: Dict[str, Any]) -> None:
    """park 结果落盘（进程重启前的迟交结果仍可被查询面读到）。

    只落**可序列化**的结果面（不含任务/协程句柄）；写盘失败诚实记日志，
    不改写进程内主存的成功（内存仍在，REST 查询不受影响）。
    """
    try:
        path = _parkStorePath(parkId)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(_parkSerializable(entry), fh, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001 - 落盘失败不影响进程内查询面
        logger.warning("park 结果落盘失败 park_id=%s: %s", parkId, e)


def _parkSerializable(entry: Dict[str, Any]) -> Dict[str, Any]:
    """park entry 的可序列化投影（剔除任务句柄等进程内对象）。"""
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def recordParkResult(parkId: str, entry: Dict[str, Any]) -> None:
    """登记/更新 park 结果（进程内有界主存 + 落盘副本）。"""
    with _parkLock:
        if parkId not in _parkResults and len(_parkResults) >= _TOOL_PARK_MAX_ENTRIES:
            oldest = next(iter(_parkResults))
            _parkResults.pop(oldest, None)
        _parkResults[parkId] = entry
    _persistParkEntry(parkId, entry)


def parkResultSnapshot(parkId: str) -> Optional[Dict[str, Any]]:
    """查询 park 结果（幂等）：进程内主存优先，未命中读落盘副本。

    返回的快照不含任务句柄；同一次完成结果重复查询返回同一份（幂等）。
    """
    with _parkLock:
        entry = _parkResults.get(parkId)
    if entry is not None:
        return _parkSerializable(entry)
    try:
        path = _parkStorePath(parkId)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
    except Exception as e:  # noqa: BLE001 - 落盘副本读不到按未命中处置
        logger.debug("park 结果落盘副本读取失败 park_id=%s: %s", parkId, e)
    return None


class ToolParkMixin:
    async def _parkedToolExecution(self, tool_name: str, params: Dict) -> Any:
        """parkable 工具的软阈值 park：超 soft 阈值不判失败，转后台继续执行。

        返回 park 信封 dict（{"parked": True, "park_id", "poll_after", ...}）；
        未超阈值返回与 run_with_timeout 同形的 (result, success, tool_source)
        三元组。同一任务继续在后台跑（不重建、不重复执行副作用命令）。
        """
        import uuid

        from neurova.core.turn_context import get_turn_session_id

        watchers = _implementationParkSymbol("_parkWatchers")
        soft = parkSoftTimeoutSeconds()
        task = asyncio.ensure_future(self._execute_tool_core(tool_name, params))
        try:
            done, _pending = await asyncio.wait({task}, timeout=soft)
        except asyncio.CancelledError:
            # 轮次停止：后台任务交由令牌清算，本层不吞取消
            task.cancel()
            raise
        if done:
            return task.result()

        parkId = f"park_{uuid.uuid4().hex[:12]}"
        pollAfter = max(1, int(soft))
        sessionId = str(get_turn_session_id() or "")
        _implementationParkSymbol("recordParkResult")(parkId, {
            "park_id": parkId,
            "tool_name": tool_name,
            "status": "running",
            "parked_at": datetime.now(timezone.utc).isoformat(),
            "poll_after": pollAfter,
            "max_wait_s": parkMaxSeconds(),
        })
        watcher = asyncio.ensure_future(
            self._parkWatcher(task, parkId, soft, tool_name, sessionId)
        )
        watchers[parkId] = watcher
        logger.info("工具 %s 超过 park 软阈值 %.1fs，转后台 park（park_id=%s）",
                    tool_name, soft, parkId)
        return {
            "parked": True,
            "park_id": parkId,
            "poll_after": pollAfter,
            "status": "parked",
            "tool_name": tool_name,
            "max_wait_s": parkMaxSeconds(),
            "message": (
                f"命令执行超过 {pollAfter}s 软阈值，已转入后台继续运行；"
                f"完成后结果会自动注入后续上下文（park_id={parkId}，亦可经 "
                f"GET /v1/tools/park/{parkId} 查询；上限 {int(parkMaxSeconds())}s，"
                "超限诚实失败）"
            ),
        }

    def _settlePark(
        self,
        parkId: str,
        toolName: str,
        sessionId: str,
        entry: Dict[str, Any],
    ) -> None:
        """登记 park 终态，并向原会话投晚到终态 hint。

        agent 模型没有调 REST 的工具，只有这条下一轮注入通路能把 park 结果/
        错误带回上下文（与超时转后台同一条 `_pending_hints`，复用单排水点）。
        """
        _implementationParkSymbol("recordParkResult")(parkId, entry)
        if not sessionId:
            return
        coordinator = getattr(self, "tool_coordinator", None)
        if coordinator is None:
            return
        try:
            completed = str(entry.get("status") or "") == "completed"
            coordinator.recordParkOutcome(
                toolName,
                parkId,
                success=bool(entry.get("success")) if completed else False,
                session_id=sessionId,
                result=entry.get("result") if completed else None,
                error=entry.get("error"),
            )
        except Exception:  # noqa: BLE001 - 回灌失败不改变已登记的 park 终态
            logger.debug("park 终态晚到回灌跳过", exc_info=True)

    async def _parkWatcher(
        self,
        task: "asyncio.Task",
        parkId: str,
        soft: float,
        toolName: str = "",
        sessionId: str = "",
    ) -> None:
        """park 后台观察者：命令跑完回灌结果（进程内 + 落盘）；超 park 上限诚实失败。"""
        _POLL_DUMP_S = 5.0
        try:
            remaining = max(1.0, parkMaxSeconds() - soft)
            done, _pending = await asyncio.wait({task}, timeout=remaining)
            if not done:
                # 超上限：诚实失败 + 放弃等待（底层执行体按各自机制收尾）
                task.cancel()
                try:
                    await asyncio.wait({task}, timeout=_POLL_DUMP_S)
                except Exception:  # noqa: BLE001 - 收尸失败不改变超时事实
                    pass
                self._settlePark(parkId, toolName, sessionId, {
                    "park_id": parkId,
                    "status": "failed",
                    "error": (f"命令超过 park 上限 {int(parkMaxSeconds())}s 仍未完成，"
                              "已终止等待（超限诚实失败）"),
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                })
                return
            try:
                result, success, _source = task.result()
            except asyncio.CancelledError:
                self._settlePark(parkId, toolName, sessionId, {
                    "park_id": parkId, "status": "failed",
                    "error": "会话已停止，park 任务取消",
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                })
                return
            except Exception as exc:  # noqa: BLE001 - 后台异常如实回灌为失败
                self._settlePark(parkId, toolName, sessionId, {
                    "park_id": parkId, "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                })
                return
            self._settlePark(parkId, toolName, sessionId, {
                "park_id": parkId,
                "status": "completed",
                "success": bool(success),
                "result": result,
                "completed_at": datetime.now(timezone.utc).isoformat(),
            })
        except asyncio.CancelledError:
            self._settlePark(parkId, toolName, sessionId, {
                "park_id": parkId, "status": "failed",
                "error": "会话已停止，park 观察者取消",
                "completed_at": datetime.now(timezone.utc).isoformat(),
            })
            raise
        finally:
            _implementationParkSymbol("_parkWatchers").pop(parkId, None)
