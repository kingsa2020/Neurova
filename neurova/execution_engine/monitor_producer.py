# -*- coding: utf-8 -*-
"""Core F-24：ToolExecutor 咽喉 → ExecutionMonitor 的真实生产者。

单一入口：`recordToolExecution` 只调 `monitor_host.get_execution_monitor()`
写指标/告警；任何异常 fail-soft（监控故障不得影响工具主流程）。
"""

from __future__ import annotations

from neurova.core.logger import get_logger

logger = get_logger(__name__)

METRIC_TOOL_EXECUTIONS_TOTAL = "tool.executions.total"
METRIC_TOOL_EXECUTIONS_FAILED = "tool.executions.failed"
METRIC_TOOL_EXECUTION_DURATION = "tool.execution.duration_ms"
#: 静态接线声明（monitor.py 的 /connections 读它，不再靠告警条数猜健康）。
PRODUCER_WIRED = True


def recordToolExecution(
    toolName: str,
    success: bool,
    executionTime: float,
    error: str = "",
) -> None:
    """记录一次工具执行到 ExecutionMonitor（指标 + 失败告警）。"""
    try:
        from neurova.execution_engine.execution_monitor import MetricType
        from neurova.execution_engine.monitor_host import get_execution_monitor

        monitor = get_execution_monitor()
        if monitor is None:
            return
        tags = {"tool": str(toolName or "unknown")}
        monitor.record_metric(
            METRIC_TOOL_EXECUTIONS_TOTAL, 1.0, MetricType.COUNTER, tags=tags
        )
        monitor.record_metric(
            METRIC_TOOL_EXECUTION_DURATION,
            max(0.0, float(executionTime or 0.0) * 1000.0),
            MetricType.TIMER,
            tags=tags,
        )
        if not success:
            monitor.record_metric(
                METRIC_TOOL_EXECUTIONS_FAILED, 1.0, MetricType.COUNTER, tags=tags
            )
            from neurova.execution_engine.execution_monitor import AlertLevel

            monitor.create_alert(
                AlertLevel.WARNING,
                f"工具执行失败: {toolName}",
                str(error or "未提供错误原因")[:500],
                source="tool_executor",
            )
    except Exception as exc:  # noqa: BLE001 - 监控旁路不得阻断主流程
        logger.debug("ExecutionMonitor 写入失败（忽略）: %s", exc)


__all__ = [
    "METRIC_TOOL_EXECUTIONS_TOTAL",
    "METRIC_TOOL_EXECUTIONS_FAILED",
    "METRIC_TOOL_EXECUTION_DURATION",
    "PRODUCER_WIRED",
    "recordToolExecution",
]
