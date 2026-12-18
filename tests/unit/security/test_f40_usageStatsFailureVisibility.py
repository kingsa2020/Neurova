# -*- coding: utf-8 -*-
"""Core F-40 残余：aigc_usage/provider_usage/cost_store 统计失败可见（计数+节流告警）。"""
from __future__ import annotations

import logging
import sqlite3

import pytest


def testAigcUsageFailureStatsAndThrottledWarning(tmp_path, monkeypatch, caplog):
    from neurova.core.aigc_usage import AigcUsageHistory

    hist = AigcUsageHistory(db_path=str(tmp_path / "aigc.db"))

    def boom():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(hist, "_ensure_conn", boom)
    with caplog.at_level(logging.WARNING):
        hist.record(kind="image")
        hist.record(kind="video")
    stats = hist.stats()
    assert stats["writeFailures"] == 2
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING and "aigc_usage" in r.getMessage()]
    assert len(warnings) == 1, f"写失败应节流为单条告警，实得 {len(warnings)}"

    with caplog.at_level(logging.WARNING):
        assert hist.summary() == {"daily": [], "totals": [], "days": 30}
    assert hist.stats()["readFailures"] == 1


def testProviderUsageFailureStatsAndErrors(tmp_path, monkeypatch, caplog):
    from neurova.core.provider_usage import ProviderUsageCollector

    collector = ProviderUsageCollector(db_path=str(tmp_path / "provider.db"))
    collector.register_provider("p1", lambda: {"plan": "pro", "balance": 1.0})

    def boom():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(collector, "_connect", boom)
    with caplog.at_level(logging.WARNING):
        assert collector.collect_all() == 0, "落盘失败不得计为采集成功"
        collector.collect_all()
    stats = collector.stats()
    assert stats["writeFailures"] == 2
    assert collector.get_errors(), "落盘失败必须进入 errors 列表"
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING and "provider_usage" in r.getMessage()]
    assert len(warnings) >= 1

    with caplog.at_level(logging.WARNING):
        assert collector.get_collected_usage() == []
    assert collector.stats()["readFailures"] == 1


def testLlmCostStoreFailureStatsAndThrottledWarning(tmp_path, monkeypatch, caplog):
    from neurova.models.cost_store import LlmCostStore

    store = LlmCostStore(db_path=str(tmp_path / "cost.db"))

    def boom():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "_connect", boom)
    with caplog.at_level(logging.WARNING):
        ok1 = store.record_call("c1", "a1", "p", "m", "chat", 1, 2, 0.1)
        ok2 = store.record_call("c2", "a1", "p", "m", "chat", 1, 2, 0.1)
    assert ok1 is False and ok2 is False
    stats = store.stats()
    assert stats["writeFailures"] == 2
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING and "llm_cost" in r.getMessage()]
    assert len(warnings) == 1, f"写失败应节流为单条告警，实得 {len(warnings)}"

    with caplog.at_level(logging.WARNING):
        assert store.query_hourly_trend() == []
    assert store.stats()["readFailures"] == 1

    assert store.rollup_hour.__self__ is store
    from datetime import datetime

    assert store.rollup_hour(datetime.now()) == 0
    assert store.stats()["writeFailures"] == 3
