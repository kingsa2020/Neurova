# -*- coding: utf-8 -*-
"""N-06 告警规则：凭据 fail-closed 近窗读数接健康检查。

- metrics 只增计数器之外另存最近 1h 时间点，健康检查按窗口取数；
- 近窗出现 fail-closed → 检查返回 False（/health 降级），窗口外清零回绿；
- 读数不可得时如实报失败，不假装健康。
"""

from __future__ import annotations


def testRecentFailuresAreCounted():
    from neurova.core.metrics import get_metrics

    metrics = get_metrics()
    before = metrics.credentialSelectionFailuresRecent(60)
    metrics.record_credential_selection_failure(
        "n06-alert-test", "select", "RuntimeError")
    assert metrics.credentialSelectionFailuresRecent(60) == before + 1


def testHealthCheckAlertsOnRecentFailure(monkeypatch):
    from neurova.api import health_checks

    class _FakeMetrics:
        def __init__(self, count):
            self.count = count

        def credentialSelectionFailuresRecent(self, windowSeconds):
            return self.count

    monkeypatch.setattr("neurova.core.metrics.get_metrics",
                        lambda: _FakeMetrics(2))
    ok, message = health_checks._make_credentialFailClosedAlert(300)()
    assert ok is False
    assert "2" in message and "fail-closed" in message

    monkeypatch.setattr("neurova.core.metrics.get_metrics",
                        lambda: _FakeMetrics(0))
    ok, message = health_checks._make_credentialFailClosedAlert(300)()
    assert ok is True
    assert "no credential fail-closed" in message


def testHealthCheckReportsMetricFailureHonestly(monkeypatch):
    from neurova.api import health_checks

    def _boom():
        raise RuntimeError("metrics unavailable")

    monkeypatch.setattr("neurova.core.metrics.get_metrics", _boom)
    ok, message = health_checks._make_credentialFailClosedAlert(300)()
    assert ok is False
    assert "unavailable" in message
