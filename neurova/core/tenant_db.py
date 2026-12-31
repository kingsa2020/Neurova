# -*- coding: utf-8 -*-
"""租户绑定数据库入口（specs/2026-12-31 §4.2.3，Batch 0）。

- `TenantConnection`：构造期必传 `TenantScope`；每次 execute/executemany 先用共享的
  `auditTenantSql` 做 AST 校验，再自动绑定 `:__tenantScope` / `:__tenantShareSegment`。
  fail-closed：审计不通过/参数形态不符/保留参数键被调用方覆盖 → `TenantScopeError`。
- `TenantQueryBuilder`：按表的新建/读取主入口，构造期必传 `TenantConnection`；表必须
  是注册表里的 SCOPED 表；INSERT 自动补租户列、UPDATE/DELETE 强制带租户谓词。
- `getTenantConnection`：经 `core/database.py` 借用连接后包装；`close()` 归还池。
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Sequence

from neurova.core.tenant_registry import TableTenancy, getTableSpec, normalizeTableName
from neurova.core.tenant_scope import (
    TENANT_SCOPE_PARAM,
    TENANT_SHARE_PARAM,
    TenantScope,
    TenantScopeError,
    tenantSqlPredicate,
)
from neurova.core.tenant_sql_audit import auditTenantSql

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_PARAMS = frozenset({TENANT_SCOPE_PARAM, TENANT_SHARE_PARAM})


def _identifier(value: str, *, label: str) -> str:
    text = str(value or "")
    if not _IDENTIFIER_RE.match(text):
        raise TenantScopeError("invalid_identifier:%s" % label)
    return text


class TenantConnection:
    """sqlite3.Connection 的租户绑定包装（安全边界）。"""

    def __init__(
        self,
        connection: Any,
        *,
        scope: TenantScope,
        registry: Optional[Dict[str, Any]] = None,
        allowSchemaStatements: bool = False,
        _onClose: Optional[Any] = None,
    ) -> None:
        if not isinstance(scope, TenantScope):
            raise TypeError("TenantScope is required")
        if connection is None or not hasattr(connection, "execute"):
            raise TypeError("sqlite3.Connection is required")
        self._conn = connection
        self._scope = scope
        self._registry = registry
        self._allowSchemaStatements = allowSchemaStatements
        self._onClose = _onClose
        self._closed = False

    @property
    def scope(self) -> TenantScope:
        return self._scope

    def _shareSegment(self) -> str:
        from neurova.knowledge.share_segment import tenantSegment

        return tenantSegment(self._scope.tenantId)

    def _bindParams(self, params: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        if params is not None and not isinstance(params, Mapping):
            raise TenantScopeError("tenant_connection_requires_named_params")
        bound: Dict[str, Any] = dict(params or {})
        conflicts = sorted(set(bound) & _RESERVED_PARAMS)
        if conflicts:
            raise TenantScopeError("reserved_tenant_param:%s" % ",".join(conflicts))
        bound[TENANT_SCOPE_PARAM] = self._scope.tenantId
        bound[TENANT_SHARE_PARAM] = self._shareSegment()
        return bound

    def _validate(self, sql: str) -> None:
        violations = auditTenantSql(
            sql,
            registry=self._registry,
            allowSchemaStatements=self._allowSchemaStatements,
        )
        if violations:
            summary = "; ".join("%s(%s)" % (v.code, v.table or "-") for v in violations)
            raise TenantScopeError("tenant_sql_violation:%s" % summary)

    def execute(self, sql: str, params: Optional[Mapping[str, Any]] = None) -> sqlite3.Cursor:
        self._validate(sql)
        return self._conn.execute(sql, self._bindParams(params))

    def executemany(self, sql: str, seqOfParams: Sequence[Optional[Mapping[str, Any]]]) -> sqlite3.Cursor:
        self._validate(sql)
        bound = [self._bindParams(params) for params in seqOfParams]
        return self._conn.executemany(sql, bound)

    def fetchAll(self, sql: str, params: Optional[Mapping[str, Any]] = None) -> List[Any]:
        return list(self.execute(sql, params).fetchall())

    def fetchOne(self, sql: str, params: Optional[Mapping[str, Any]] = None) -> Optional[Any]:
        return self.execute(sql, params).fetchone()

    @contextmanager
    def transaction(self) -> Iterator["TenantConnection"]:
        try:
            yield self
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._onClose is not None:
            self._onClose(self._conn)


def getTenantConnection(
    scope: TenantScope,
    dbPath: Optional[str] = None,
    *,
    registry: Optional[Dict[str, Any]] = None,
) -> TenantConnection:
    """借用池化连接并包装为租户绑定入口；用毕必须 `close()` 归还池。"""
    from neurova.core.database import get_short_connection, release_short_connection

    connection = get_short_connection(dbPath)
    return TenantConnection(
        connection,
        scope=scope,
        registry=registry,
        _onClose=lambda conn: release_short_connection(conn),
    )


@contextmanager
def openTenantConnection(
    scope: TenantScope,
    dbPath: Optional[str] = None,
    *,
    registry: Optional[Dict[str, Any]] = None,
) -> Iterator[TenantConnection]:
    wrapped = getTenantConnection(scope, dbPath, registry=registry)
    try:
        yield wrapped
    finally:
        wrapped.close()


class TenantSelectQuery:
    """SELECT 小构造器：始终附加租户谓词；where 片段仅允许用命名参数。"""

    def __init__(self, builder: "TenantQueryBuilder", columns: Sequence[str]) -> None:
        self._builder = builder
        self._columns = [_identifier(col, label="column") if col != "*" else "*" for col in columns]
        self._where: List[str] = []
        self._params: Dict[str, Any] = {}
        self._orderBy = ""
        self._limit: Optional[int] = None
        self._offset: Optional[int] = None

    def where(self, clause: str, params: Optional[Mapping[str, Any]] = None) -> "TenantSelectQuery":
        if not str(clause or "").strip():
            return self
        self._where.append("(%s)" % clause)
        for key, value in dict(params or {}).items():
            _identifier(key, label="param")
            if key in self._params:
                raise TenantScopeError("duplicate_query_param:%s" % key)
            self._params[key] = value
        return self

    def orderBy(self, clause: str) -> "TenantSelectQuery":
        for part in str(clause or "").split(","):
            tokens = part.strip().split()
            if not tokens:
                continue
            _identifier(tokens[0], label="orderBy")
            if len(tokens) > 1 and tokens[1].upper() not in ("ASC", "DESC"):
                raise TenantScopeError("invalid_order_direction")
        self._orderBy = str(clause or "").strip()
        return self

    def limit(self, limit: int, offset: Optional[int] = None) -> "TenantSelectQuery":
        if not isinstance(limit, int) or limit < 0:
            raise TenantScopeError("invalid_limit")
        if offset is not None and (not isinstance(offset, int) or offset < 0):
            raise TenantScopeError("invalid_offset")
        self._limit = limit
        self._offset = offset
        return self

    def _buildSql(self) -> str:
        spec = self._builder._spec
        table = self._builder._table
        columns = ", ".join(self._columns)
        clauses = [tenantSqlPredicate()] + list(self._where)
        sql = "SELECT %s FROM %s WHERE %s" % (columns, table, " AND ".join(clauses))
        if self._orderBy:
            sql += " ORDER BY %s" % self._orderBy
        if self._limit is not None:
            sql += " LIMIT :__limit"
            if self._offset is not None:
                sql += " OFFSET :__offset"
        return sql

    def fetchAll(self) -> List[Any]:
        sql = self._buildSql()
        params = dict(self._params)
        if self._limit is not None:
            params["__limit"] = self._limit
            if self._offset is not None:
                params["__offset"] = self._offset
        return self._builder._connection.fetchAll(sql, params)

    def fetchOne(self) -> Optional[Any]:
        sql = self._buildSql()
        params = dict(self._params)
        if self._limit is not None:
            params["__limit"] = self._limit
            if self._offset is not None:
                params["__offset"] = self._offset
        else:
            sql += " LIMIT 1"
        return self._builder._connection.fetchOne(sql, params)


class TenantQueryBuilder:
    """按表构造租户安全 SQL 的主入口（表必须是注册表 SCOPED 表）。"""

    def __init__(self, connection: TenantConnection, *, table: str) -> None:
        if not isinstance(connection, TenantConnection):
            raise TypeError("TenantConnection is required")
        normalized = normalizeTableName(table)
        spec = getTableSpec(normalized, registry=connection._registry)
        if spec is None:
            raise TenantScopeError("unknown_table:%s" % normalized)
        if spec.tenancy is not TableTenancy.SCOPED:
            raise TenantScopeError("table_not_scoped:%s(%s)" % (normalized, spec.tenancy.value))
        self._connection = connection
        self._spec = spec
        self._table = _identifier(spec.table, label="table")

    @property
    def scope(self) -> TenantScope:
        return self._connection.scope

    def _namedValues(self, values: Mapping[str, Any], *, forbidTenant: bool = True) -> List[str]:
        columns: List[str] = []
        for key in values:
            name = _identifier(key, label="column")
            if forbidTenant and name.lower() == self._spec.column.lower():
                raise TenantScopeError("tenant_column_caller_controlled")
            columns.append(name)
        return columns

    def insert(self, values: Mapping[str, Any], *, orIgnore: bool = False) -> None:
        columns = self._namedValues(values)
        placeholders = [":_v%d" % index for index in range(len(columns))]
        paramNames = ["_v%d" % index for index in range(len(columns))]
        allColumns = columns + [self._spec.column]
        allPlaceholders = placeholders + [":%s" % TENANT_SCOPE_PARAM]
        verb = "INSERT OR IGNORE INTO" if orIgnore else "INSERT INTO"
        sql = "%s %s (%s) VALUES (%s)" % (
            verb,
            self._table,
            ", ".join(allColumns),
            ", ".join(allPlaceholders),
        )
        params = {paramNames[i]: list(values.values())[i] for i in range(len(columns))}
        self._connection.execute(sql, params)

    def update(
        self,
        values: Mapping[str, Any],
        *,
        where: str = "",
        whereParams: Optional[Mapping[str, Any]] = None,
    ) -> int:
        columns = self._namedValues(values)
        if not columns:
            raise TenantScopeError("update_requires_values")
        setClauses = ["%s = :_v%d" % (columns[i], i) for i in range(len(columns))]
        params: Dict[str, Any] = {"_v%d" % i: list(values.values())[i] for i in range(len(columns))}
        for key, value in dict(whereParams or {}).items():
            _identifier(key, label="param")
            params[key] = value
        clauses = [tenantSqlPredicate()]
        if str(where or "").strip():
            clauses.append("(%s)" % where)
        sql = "UPDATE %s SET %s WHERE %s" % (self._table, ", ".join(setClauses), " AND ".join(clauses))
        return self._connection.execute(sql, params).rowcount

    def delete(self, *, where: str = "", whereParams: Optional[Mapping[str, Any]] = None) -> int:
        params: Dict[str, Any] = {}
        for key, value in dict(whereParams or {}).items():
            _identifier(key, label="param")
            params[key] = value
        clauses = [tenantSqlPredicate()]
        if str(where or "").strip():
            clauses.append("(%s)" % where)
        sql = "DELETE FROM %s WHERE %s" % (self._table, " AND ".join(clauses))
        return self._connection.execute(sql, params).rowcount

    def select(self, columns: Sequence[str] = ("*",)) -> TenantSelectQuery:
        return TenantSelectQuery(self, columns)