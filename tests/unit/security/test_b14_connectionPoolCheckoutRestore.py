# -*- coding: utf-8 -*-
"""B14 残余：连接归还不再重复 SELECT 1/PRAGMA；校验与基线复原统一在借出时做。"""
from __future__ import annotations

import sqlite3

from neurova.core.connection_pool import SQLiteConnectionPool


def testReturnDoesNotValidateAndCheckoutRestoresPragmaBaseline(tmp_path):
    db = str(tmp_path / "b14pool.db")
    conn0 = sqlite3.connect(db)
    conn0.execute("CREATE TABLE t(a INTEGER)")
    conn0.commit()
    conn0.close()
    pool = SQLiteConnectionPool(db, max_connections=1, timeout=3.0)
    try:
        conn = pool.get_connection()
        expected_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        conn.execute("PRAGMA busy_timeout=1")
        conn.execute("PRAGMA foreign_keys=OFF")

        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        assert pool.return_connection(conn) is True
        upper = " | ".join(statements).upper()
        assert "SELECT 1" not in upper and "PRAGMA" not in upper, (
            f"归还路径不应重复校验/复跑 PRAGMA（应在借出时统一做）：{statements}")

        reused = pool.get_connection()
        checkoutSql = " | ".join(statements).upper()
        assert "SELECT 1" in checkoutSql and "PRAGMA" in checkoutSql, (
            f"借出路径缺连接验证或 PRAGMA 基线复原：{statements}")
        assert reused.execute("PRAGMA busy_timeout").fetchone()[0] == expected_timeout
        assert reused.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        reused.set_trace_callback(None)
        pool.return_connection(reused)
    finally:
        pool.close_all()
