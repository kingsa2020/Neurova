# -*- coding: utf-8 -*-
"""Core F-36：PooledConnection close 后访问显式报错、不重新借出泄漏；_ensure 并发双检只借一条。"""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest


@pytest.fixture()
def dbPath(tmp_path):
    from neurova.core import connection_pool as cp
    from neurova.core.database import close_all_pools

    close_all_pools()
    cp._pools.clear()
    db = str(tmp_path / "pooled_life.db")
    cp.get_connection_pool(db, max_connections=2)
    yield db
    close_all_pools()
    cp._pools.clear()


def testClosedHandleRejectsFurtherUseWithoutLeaking(dbPath):
    from neurova.core import connection_pool as cp
    from neurova.core.pooled_connection import PooledConnection

    handle = PooledConnection(dbPath)
    handle.execute("CREATE TABLE t(a INTEGER)")
    pool = dict(cp.iter_pools())[dbPath]
    handle.close()
    assert pool.active_count == 0

    with pytest.raises(sqlite3.ProgrammingError):
        handle.execute("SELECT 1")
    assert pool.active_count == 0, "close 后访问又借出连接且未归还"


def testConcurrentEnsureBorrowsSingleConnection(dbPath, monkeypatch):
    from neurova.core import connection_pool as cp
    from neurova.core import database as databaseModule
    from neurova.core.pooled_connection import PooledConnection

    realGet = databaseModule.get_short_connection
    borrowCount = []
    countLock = threading.Lock()

    def slowBorrow(path):
        with countLock:
            borrowCount.append(1)
        time.sleep(0.05)
        return realGet(path)

    monkeypatch.setattr(databaseModule, "get_short_connection", slowBorrow)
    handle = PooledConnection(dbPath)
    barrier = threading.Barrier(2)
    errors = []

    def worker():
        try:
            barrier.wait(timeout=2)
            handle.execute("SELECT 1")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert errors == []
    assert len(borrowCount) == 1, f"_ensure 并发首次访问借出多条连接: {len(borrowCount)}"
    pool = dict(cp.iter_pools())[dbPath]
    assert pool.active_count == 1
    handle.close()
    assert pool.active_count == 0
