"""工具轨迹与超时运行辅助族。"""
from typing import Any, Dict

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["ToolRuntimeMixin"]


class ToolRuntimeMixin:
    def _recordToolSpanEvent(self, tool_name: str, event_type: str, data: Dict[str, Any]) -> None:
        """S1 轨迹生产点：把工具事件落到当前活动轨迹（P3-2 span 轨迹）。

        benchmark 侧 `_toolFactsFromTrace` 读 tool_call_start 聚合 toolCalls；
        swarm member 轨迹在 member 任务上下文内经 get_trace_id() 命中。
        不进 H-4 事件账本（账本纪律：正文与高频细节不进账本）；
        无活动轨迹/轨迹面故障时 no-op（fail-open，不阻断工具执行）。
        """
        try:
            from neurova.core.trace_context import get_trace_id
            from neurova.core.trace_recorder import get_trajectory_recorder

            traceId = get_trace_id()
            if not traceId:
                return
            get_trajectory_recorder().record_event(traceId, event_type, data)
        except Exception:  # noqa: BLE001 - 轨迹是增强面，故障不阻断执行
            logger.debug("工具轨迹事件落点失败（忽略）", exc_info=True)


    def _resolveToolTimeoutSeconds(self, tool_name: str) -> float:
        """U7：工具执行超时的单源解析。

        优先读 schema 的 runtime.default_timeout_ms 声明，并经
        clampRuntimeTimeoutMs 钳进 [1000, 800000]ms——**声明与执行体不一致时
        以执行体钳制为准**；未声明 / 声明非法回落既有 per-tool 超时表
        （agent/tool_coordinator.get_tool_timeout），存量口径零变化。
        """
        from neurova.builtin_tools import clampRuntimeTimeoutMs, get_builtin_tool_runtime

        runtime = get_builtin_tool_runtime(tool_name)
        if runtime:
            declared = runtime.get("default_timeout_ms")
            if isinstance(declared, (int, float)) and not isinstance(declared, bool) and declared > 0:
                try:
                    return clampRuntimeTimeoutMs(declared) / 1000.0
                except (TypeError, ValueError):
                    pass  # 非法声明按未声明处理，回落超时表
        from neurova.agent.tool_coordinator import get_tool_timeout

        # 资源治理 P1-1：表值/缺省的钳制收口在 get_tool_timeout 单点
        # （core/timeout_policy），此处不再二次钳——保持测试/调用方打桩接缝。
        return get_tool_timeout(tool_name)
