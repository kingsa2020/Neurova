# -*- coding: utf-8 -*-
"""TenantConnection / TenantQueryBuilder / TenantScopedRepository（Batch 0）。"""

from __future__ import annotations

import sqlite3

import pytest

from neurova.core.tenant_db import TenantConnection, TenantQueryBuilder
from neurova.core.tenant_registry import TableScopeSpec, TableTenancy
from neurova.core.tenant_repository import TenantScopedRepository, TenantScopeMismatch
from neurova.core.tenant_scope import TenantScope, TenantScopeError

REG = {
    "items": TableScopeSpec(table="items", tenancy=TableTenancy.SCOPED),
    "items_share": TableScopeSpec(
        table="items_share", tenancy=TableTenancy.SCOPED, shareColumn="shared_with_json"
    ),
    "global_log": TableScopeSpec(table="global_log", tenancy=TableTenancy.GLOBAL, reason="全局"),
}


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE items (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT);
        CREATE TABLE items_share (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, shared_with_json TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE global_log (id TEXT PRIMARY KEY, msg TEXT);
        """
    )
    yield conn
    conn.close()


def wrapped(db, tenant="t1", **kwargs):
    return TenantConnection(db, scope=TenantScope(tenant), registry=REG, **kwargs)


def test_connectionRequiresTenantScopeType(db):
    with pytest.raises(TypeError):
        TenantConnection(db)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        TenantConnection(db, scope="t1")  # type: ignore[arg-type]


def test_connectionRejectsUnsafeSqlAndDoesNotExecute(db):
    tc = wrapped(db)
    with pytest.raises(TenantScopeError):
        tc.execute("SELECT * FROM items")
    # 确实未执行/未写入：INSERT 缺 tenant 被拦后表为空
    with pytest.raises(TenantScopeError):
        tc.execute("INSERT INTO items (id, name) VALUES (:id, :name)", {"id": "1", "name": "x"})
    assert db.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_connectionRejectsReservedParamOverride(db):
    tc = wrapped(db)
    with pytest.raises(TenantScopeError):
        tc.execute(
            "SELECT * FROM items WHERE tenant_id = :__tenantScope",
            {"__tenantScope": "t2"},
        )


def test_connectionRejectsPositionalParams(db):
    tc = wrapped(db)
    with pytest.raises(TenantScopeError):
        tc.execute("SELECT * FROM items WHERE tenant_id = :__tenantScope", ["t1"])  # type: ignore[arg-type]


def test_connectionBindsScopeAndReadsOnlyOwnTenant(db):
    db.execute("INSERT INTO items VALUES ('a', 't1', 'one'), ('b', 't2', 'two')")
    tc = wrapped(db, "t1")
    rows = tc.fetchAll("SELECT * FROM items WHERE tenant_id = :__tenantScope ORDER BY id")
    assert [r["id"] for r in rows] == ["a"]
    one = tc.fetchOne(
        "SELECT * FROM items WHERE tenant_id = :__tenantScope AND id = :id", {"id": "b"}
    )
    assert one is None


def test_connectionAllowsShareReadForRegisteredTable(db):
    db.execute(
        "INSERT INTO items_share VALUES ('a', 't1', '[]'), ('b', 't2', '[\"tenant:t1\"]'), ('c', 't3', '[]')"
    )
    tc = wrapped(db, "t1")
    legal = (
        "SELECT id FROM items_share d WHERE "
        "(d.tenant_id = :__tenantScope OR EXISTS"
        " (SELECT 1 FROM json_each(d.shared_with_json) WHERE value = :__tenantShareSegment))"
    )
    flat = (
        "SELECT id FROM items_share d WHERE "
        "d.tenant_id = :__tenantScope OR EXISTS"
        " (SELECT 1 FROM json_each(d.shared_with_json) WHERE value = :__tenantShareSegment)"
    )
    assert [r["id"] for r in tc.fetchAll(legal)] == ["a", "b"]
    assert [r["id"] for r in tc.fetchAll(flat)] == ["a", "b"]
    # 未登记的绕过形状被拒：OR 分支无约束
    with pytest.raises(TenantScopeError):
        tc.execute("SELECT id FROM items_share WHERE d.tenant_id = :__tenantScope OR 1 = 1")


def test_connectionTransactionRollsBackOnError(db):
    tc = wrapped(db)
    with pytest.raises(RuntimeError):
        with tc.transaction():
            tc.execute(
                "INSERT INTO items (id, tenant_id, name) VALUES (:id, :__tenantScope, :name)",
                {"id": "x", "name": "n"},
            )
            raise RuntimeError("boom")
    assert db.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_builderInsertAutoTenantAndForbidsCallerTenant(db):
    tc = wrapped(db, "t1")
    builder = TenantQueryBuilder(tc, table="items")
    builder.insert({"id": "a", "name": "one"})
    with pytest.raises(TenantScopeError):
        builder.insert({"id": "b", "tenant_id": "t2", "name": "bad"})
    rows = builder.select(["id", "tenant_id", "name"]).orderBy("id").fetchAll()
    assert [(r["id"], r["tenant_id"]) for r in rows] == [("a", "t1")]


def test_builderUpdateDeleteAlwaysScopedToTenant(db):
    db.execute("INSERT INTO items VALUES ('a', 't1', 'one'), ('b', 't2', 'two')")
    builder = TenantQueryBuilder(wrapped(db, "t1"), table="items")
    assert builder.update({"name": "changed"}, where="id = :id", whereParams={"id": "b"}) == 0
    assert builder.update({"name": "changed"}, where="id = :id", whereParams={"id": "a"}) == 1
    assert builder.delete(where="id = :id", whereParams={"id": "b"}) == 0
    assert builder.delete() == 1
    left = db.execute("SELECT id FROM items ORDER BY id").fetchall()
    assert [r["id"] for r in left] == ["b"]


def test_builderRejectsUnknownOrGlobalTable(db):
    tc = wrapped(db)
    for table in ("mystery", "global_log"):
        with pytest.raises(TenantScopeError):
            TenantQueryBuilder(tc, table=table)


def test_scopeRepositoryRequiresScopeAndMatchesRows():
    class Repo(TenantScopedRepository):
        pass

    with pytest.raises(TypeError):
        Repo()  # type: ignore[call-arg]
    repo = Repo(scope=TenantScope("t1"))
    assert repo.scope.tenantId == "t1"
    repo.requireSameScope({"tenant_id": "t1"})
    with pytest.raises(TenantScopeMismatch):
        repo.requireSameScope({"tenant_id": "t2"})