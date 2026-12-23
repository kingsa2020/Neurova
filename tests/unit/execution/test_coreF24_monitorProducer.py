# -*- coding: utf-8 -*-
"""Core F-24：监控宿主单源 + ToolExecutor 真实生产者接线。"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]


class TestMonitorHostSingleSource:
    def testSharedCoreShellRetired(self):
        assert not (REPO / "neurova" / "shared_core" / "execution_engine.py").exists(), \
            "shared_core.execution_engine 外壳应已退役，监控宿主只保留 execution_engine.monitor_host"

    def testMonitorEndpointsUseMonitorHost(self):
        src = (REPO / "neurova" / "api" / "endpoints" / "monitor.py").read_text(encoding="utf-8")
        assert "shared_core.execution_engine" not in src
        assert "get_execution_monitor" in src

    def testToolExecutorIsRealProducer(self):
        src = (REPO / "neurova" / "tool_layers" / "tool_executor_impl.py").read_text(encoding="utf-8")
        assert "recordToolExecution" in src, \
            "ToolExecutor 咽喉必须把工具执行写入 ExecutionMonitor（监控生产者接线）"


class TestMonitorProducer:
    def testProducerRecordsMetricAndFailureAlert(self):
        from neurova.execution_engine.execution_monitor import AlertLevel
        from neurova.execution_engine.monitor_host import get_execution_monitor
        from neurova.execution_engine.monitor_producer import (
            METRIC_TOOL_EXECUTIONS_FAILED,
            METRIC_TOOL_EXECUTIONS_TOTAL,
            recordToolExecution,
        )

        monitor = get_execution_monitor()
        assert monitor is not None
        beforeTotal = len(monitor.get_metrics(METRIC_TOOL_EXECUTIONS_TOTAL))
        recordToolExecution("probe_tool", True, 0.01)
        recordToolExecution("probe_tool", False, 0.02, error="boom")
        assert len(monitor.get_metrics(METRIC_TOOL_EXECUTIONS_TOTAL)) >= beforeTotal + 2
        assert monitor.get_metrics(METRIC_TOOL_EXECUTIONS_FAILED), "失败工具调用必须记失败指标"
        warnings = [a for a in monitor.get_alerts(level=AlertLevel.WARNING)
                    if "probe_tool" in a.title]
        assert warnings, "失败工具调用必须生成告警（/alerts 不再恒空）"


class TestConnectionsReportsWiredProducer:
    def testConnectionsReportsConnectedWhenProducerWired(self):
        from fastapi.testclient import TestClient

        from neurova.api.app import create_app
        from neurova.api.auth import create_access_token

        headers = {"Authorization": f"Bearer {create_access_token({'sub': 'f24-user', 'role': 'admin'})}"}
        with TestClient(create_app()) as client:
            resp = client.get("/api/v1/monitor/connections", headers=headers)
            assert resp.status_code == 200
            rows = resp.json()
            rows = rows.get("data") if isinstance(rows, dict) and "data" in rows else rows
            row = next(r for r in rows if r.get("name") == "Execution Monitor")
            assert row.get("status") == "connected", row
            assert "no alert producer wired" not in str(row.get("detail", "")), row
