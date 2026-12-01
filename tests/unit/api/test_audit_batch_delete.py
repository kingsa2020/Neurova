"""审计日志全选批量删除契约（审计面清理功能）。

审计日志是哈希链（S4 防篡改）：按 id 批量删除后，**剩余行必须重建链**
（prev_hash/entry_hash 重算），否则 verifyChain 必断——删一半留一半
比不删更糟（完整性校验说谎）。

契约：
- AuditLogger.deleteEntries(ids) 删指定 id、返回删除条数、剩余行链完整；
- POST /api/v1/audit/delete（admin 门）：body {ids: [...]} → {deleted: n}；
- 空 ids → 400（不是静默成功）；非 admin → 403。
"""
import datetime
import os
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_audit_batch_del_1")

from neurova.api.deps import get_current_user
from neurova.api.endpoints import audit
from neurova.security.audit_logger import (
    AuditEventType,
    AuditLogEntry,
    AuditLogger,
    AuditSeverity,
)
from tests.auth_headers import overrideIdentity

MOCK_ADMIN = {"user_id": "a1", "username": "admin1", "role": "admin"}
MOCK_USER = {"user_id": "u1", "username": "user1", "role": "user"}


@pytest.fixture()
def seeded_logger(tmp_path, monkeypatch):
    """单例重定向到 tmp_path 并播种 4 条链上记录。"""
    saved = AuditLogger._instance
    AuditLogger._instance = None
    try:
        lg = AuditLogger(db_path=str(tmp_path / "audit.db"))
        monkeypatch.setattr(audit, "get_audit_logger", lambda *a, **k: lg)
        now = time.time()
        for i in range(4):
            lg.log(AuditLogEntry(
                event_type=AuditEventType.SYSTEM_EVENT,
                severity=AuditSeverity.LOW if i % 2 else AuditSeverity.MEDIUM,
                user_id=f"u{i}", action=f"act_{i}", resource_type="r",
                resource_id=f"rid_{i}", details={"idx": i}, timestamp=now - i,
            ))
        yield lg
    finally:
        AuditLogger._instance = saved


def _ids(lg, n):
    conn = lg._get_conn()
    try:
        rows = conn.execute(
            "SELECT id FROM audit_logs ORDER BY id LIMIT ?", (n,)
        ).fetchall()
        return [str(r["id"]) for r in rows]
    finally:
        lg._close_conn(conn)


class TestAuditLoggerBatchDelete:
    def test_delete_entries_removes_and_rebuilds_chain(self, seeded_logger):
        """删 2 条后：总数减 2，verifyChain 仍 ok（链重建成功）。"""
        lg = seeded_logger
        ids = _ids(lg, 2)
        deleted = lg.deleteEntries(ids)
        assert deleted == 2
        conn = lg._get_conn()
        try:
            total = conn.execute("SELECT COUNT(*) c FROM audit_logs").fetchone()["c"]
        finally:
            lg._close_conn(conn)
        assert total == 2
        ok, broken = lg.verifyChain()
        assert ok is True, f"删除后链断裂: {broken}"

    def test_delete_entries_empty_ids_noop(self, seeded_logger):
        assert seeded_logger.deleteEntries([]) == 0
        ok, _ = seeded_logger.verifyChain()
        assert ok is True

    def test_delete_entries_unknown_ids_noop(self, seeded_logger):
        assert seeded_logger.deleteEntries(["999999"]) == 0
        ok, _ = seeded_logger.verifyChain()
        assert ok is True


@pytest.fixture()
def admin_client(seeded_logger):
    app = FastAPI()
    app.include_router(audit.router, prefix="/api/v1/audit")
    overrideIdentity(app, MOCK_ADMIN)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


class TestDbIdProjection:
    def test_list_items_carry_db_id_for_delete_addressing(self, admin_client, seeded_logger):
        """列表投影必须带 db_id（前端全选批量删除按它寻址）。"""
        r = admin_client.get("/api/v1/audit")
        assert r.status_code == 200
        items = r.json()["data"]["items"]
        assert items and all(isinstance(i["db_id"], int) for i in items)
        # 种子 i=0 时间戳最新（now-0），timestamp DESC → items[0]=插入序 1，items[-1]=插入序 4
        assert items[0]["db_id"] == int(_ids(seeded_logger, 1)[0])
        assert items[-1]["db_id"] == int(_ids(seeded_logger, 4)[3])


class TestAuditDeleteEndpoint:
    def test_admin_deletes_by_ids(self, admin_client, seeded_logger):
        ids = _ids(seeded_logger, 2)
        r = admin_client.post("/api/v1/audit/delete", json={"ids": ids})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["data"]["deleted"] == 2
        ok, _ = seeded_logger.verifyChain()
        assert ok is True

    def test_empty_ids_rejected(self, admin_client):
        # 空 ids 由模型层 min_length=1 拒收（422 校验契约），不静默成功
        r = admin_client.post("/api/v1/audit/delete", json={"ids": []})
        assert r.status_code == 422, r.text

    def test_non_admin_forbidden_403(self, seeded_logger):
        app = FastAPI()
        app.include_router(audit.router, prefix="/api/v1/audit")
        overrideIdentity(app, MOCK_USER)
        with TestClient(app, raise_server_exceptions=False) as c:
            r = c.post("/api/v1/audit/delete", json={"ids": ["1"]})
            assert r.status_code == 403, r.text
        app.dependency_overrides.clear()