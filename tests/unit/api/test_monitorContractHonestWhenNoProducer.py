# -*- coding: utf-8 -*-
"""`/api/v1/monitor/*` 的生产者接线契约（Core F-24 收口）。

F-24 前：ExecutionMonitor 14 个写入方法无生产者，`/connections` 报
`no alert producer wired`。F-24 后：ToolExecutor 咽喉经
`execution_engine.monitor_producer.recordToolExecution` 写指标/失败告警，
`/connections` 如实报 producer wired；本档由「无写侧」改判为「有写侧」，
防止以后又把生产者摘掉却仍报 connected。
"""
from __future__ import annotations

import ast
import pathlib

from tests.ast_scan import parseSource

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
MONITOR_ENDPOINT = REPO_ROOT / "neurova" / "api" / "endpoints" / "monitor.py"
MONITOR_PRODUCER = REPO_ROOT / "neurova" / "execution_engine" / "monitor_producer.py"
MONITOR_ROW_NAME = "Execution Monitor"


def _adminHeaders():
    from neurova.api.auth import create_access_token

    return {"Authorization": f"Bearer {create_access_token({'sub': 'b78-user', 'role': 'admin'})}"}


def _connections(client):
    resp = client.get("/api/v1/monitor/connections", headers=_adminHeaders())
    assert resp.status_code == 200, f"connections 端点没通：{resp.status_code} {resp.text[:200]}"
    body = resp.json()
    rows = body.get("data") if isinstance(body, dict) and "data" in body else body
    assert isinstance(rows, list), f"connections 回包不是数组：{type(rows).__name__}"
    return rows


def test_monitorRowReportsConnectedOnlyWithWiredProducer():
    """生产者接线是静态事实；摘掉 PRODUCER_WIRED 就会与 true 分支不一致。"""
    from fastapi.testclient import TestClient

    from neurova.api.app import create_app
    from neurova.execution_engine.monitor_producer import PRODUCER_WIRED

    assert PRODUCER_WIRED is True
    with TestClient(create_app()) as client:
        rows = _connections(client)

    row = next((r for r in rows if r.get("name") == MONITOR_ROW_NAME), None)
    assert row is not None, f"connections 里没有 {MONITOR_ROW_NAME} 这一行：{[r.get('name') for r in rows]}"
    assert row.get("status") == "connected", f"生产已接线却仍报未连接：{row}"
    assert row.get("detail") == "tool executor producer wired", row


def test_connectionsStatusIsNotDerivedFromAlertCount():
    """status 不许由告警条数三元反推（那条旧写法把无生产者伪装成健康）。"""
    tree = parseSource(MONITOR_ENDPOINT.read_text(encoding="utf-8", errors="replace"))
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.AsyncFunctionDef) and n.name == "get_connections"), None)
    assert fn is not None, "找不到 `get_connections`——端点被搬走了，本判据要跟着改"

    offenders = []
    for call in (c for c in ast.walk(fn) if isinstance(c, ast.Call)):
        func = call.func
        name = getattr(func, "id", None) or getattr(func, "attr", None)
        if name != "ConnectionStatus":
            continue
        for kw in call.keywords or []:
            if kw.arg == "status" and isinstance(kw.value, ast.IfExp):
                offenders.append(ast.unparse(call))
    assert not offenders, f"这一行又回到「按条数猜健康」的写法：{offenders}"


def test_producerWritesMetricAndAlertOnFailure():
    """真生产者：ToolExecutor 路径经 recordToolExecution 写指标 + 失败告警。"""
    from neurova.execution_engine.execution_monitor import AlertLevel
    from neurova.execution_engine.monitor_host import get_execution_monitor
    from neurova.execution_engine.monitor_producer import (
        METRIC_TOOL_EXECUTIONS_TOTAL,
        recordToolExecution,
    )

    assert "recordToolExecution" in MONITOR_PRODUCER.read_text(encoding="utf-8")
    monitor = get_execution_monitor()
    assert monitor is not None
    before = len(monitor.get_metrics(METRIC_TOOL_EXECUTIONS_TOTAL))
    recordToolExecution("contract_probe", False, 0.01, error="probe failure")
    assert len(monitor.get_metrics(METRIC_TOOL_EXECUTIONS_TOTAL)) > before
    assert any("contract_probe" in a.title for a in monitor.get_alerts(level=AlertLevel.WARNING))


def test_alertsReaderIsLiveWhenAProducerWrites():
    """正控：写一条告警进监控器，`/alerts` 必须读回那一条。"""
    from fastapi.testclient import TestClient

    from neurova.api.app import create_app
    from neurova.execution_engine.execution_monitor import AlertLevel
    from neurova.execution_engine.monitor_host import get_execution_monitor

    monitor = get_execution_monitor()
    assert monitor is not None
    type(monitor).create_alert(monitor, AlertLevel.WARNING, "b78 正控", "判据写入的一条告警",
                               source="judgment")

    with TestClient(create_app()) as client:
        resp = client.get("/api/v1/monitor/alerts", headers=_adminHeaders())
        assert resp.status_code == 200, f"alerts 端点没通：{resp.status_code}"
        body = resp.json()
        rows = body.get("data") if isinstance(body, dict) and "data" in body else body
    titles = [r.get("title") for r in rows] if isinstance(rows, list) else []
    assert "b78 正控" in titles, f"写了却读不回来（读侧才是坏的）：{titles}"
