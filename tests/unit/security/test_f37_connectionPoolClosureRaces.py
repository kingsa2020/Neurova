# -*- coding: utf-8 -*-
"""Core F-37：连接池 close_all 期间借出连接归还即关闭、不塞回关闭池；归还恢复 WAL。"""
from __future__ import annotations

import sqlite3

import pytest

from neurova.core.connection_pool import SQLiteConnectionPool


def _pool(tmp_path, name="f37.db", maxConn=2):
    db = str(tmp_path / name)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t(a INTEGER)")
    conn.commit()
    conn.close()
    return SQLiteConnectionPool(db, max_connections=maxConn)


def testContextManagerClosesBorrowedConnectionWhenPoolClosed(tmp_path):
    pool = _pool(tmp_path)
    with pool.connection() as conn:
        pool.close_all()
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def testReturnAfterCloseAllClosesConnectionAndDoesNotRequeue(tmp_path):
    pool = _pool(tmp_path)
    conn = pool.get_connection()
    pool.close_all()

    returned = pool.return_connection(conn)

    assert returned is True, "关闭池后归还应被接收并关闭连接"
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")
    assert pool.pool_size == 0 and pool.total_count == 0


def testReturnRestoresWalJournalMode(tmp_path):
    pool = _pool(tmp_path, "f37_wal.db", maxConn=1)
    conn = pool.get_connection()
    conn.execute("PRAGMA journal_mode=DELETE")
    pool.return_connection(conn)

    reused = pool.get_connection()
    mode = reused.execute("PRAGMA journal_mode").fetchone()[0]
    pool.return_connection(reused)
    pool.close_all()
    assert str(mode).lower() == "wal", f"归还未恢复 WAL（当前 {mode}）"
