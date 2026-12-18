# -*- coding: utf-8 -*-
"""Core F-40：UsageHistoryStore 常驻连接可 close/reset 关闭；record 失败计数+节流告警。"""
from __future__ import annotations

import logging
import sqlite3

import pytest

from neurova.core import usage_history as module
from neurova.core.usage_history import UsageHistoryStore


def testStoreCloseReleasesConnection(tmp_path):
    store = UsageHistoryStore(str(tmp_path / "usage.db"))
    store.record(model="m1", prompt_tokens=1, completion_tokens=1)
    conn = store._conn
    assert conn is not None

    store.close()

    assert store._conn is None
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")
    store.close()  # 幂等


def testResetUsageHistoryClosesOldStore(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_USAGE_HISTORY_DB", str(tmp_path / "reset.db"))
    store = UsageHistoryStore()
    store.record(model="m1", prompt_tokens=2, completion_tokens=1)
    conn = store._conn
    module._usage_history = store
    try:
        module.reset_usage_history()
    finally:
        module._usage_history = None

    assert store._conn is None
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def testRecordFailureIsCountedAndThrottledWarned(tmp_path, monkeypatch, caplog):
    store = UsageHistoryStore(str(tmp_path / "fail.db"))

    def boom():
        raise RuntimeError("disk io exploded")

    monkeypatch.setattr(store, "_ensure_conn", boom)
    with caplog.at_level(logging.WARNING):
        store.record(model="m1", prompt_tokens=1, completion_tokens=1)
        store.record(model="m1", prompt_tokens=1, completion_tokens=1)

    assert store.writeStats()["writeFailures"] == 2
    warnings = [r for r in caplog.records if "写入失败" in r.getMessage()]
    assert len(warnings) == 1, f"失败告警未按窗口节流: {len(warnings)}"
