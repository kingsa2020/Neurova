# -*- coding: utf-8 -*-
"""租户 SQL 审计（specs/2026-12-31 §4.2.2，Batch 0）。

纯函数 `auditTenantSql(sql, ...)`：运行时 `TenantConnection` 与静态守卫测试共用同一实现。
使用 sqlglot（requirements.txt 已声明 >=25.0）解析 SQLite 方言，规则保守、fail-closed：
- 未解析/多语句/不支持语句 → 违规；
- 表必须在 `TENANT_TABLE_REGISTRY` 登记（unknown_table 即违规）；
- `PENDING` 表禁止走严格路径；
- `SCOPED` 表每个引用必须带 `:__tenantScope` 约束（AND 任一子项、OR 每个分支都要有）；
  仅登记了 `shareColumn` 的表的只读 SELECT 允许登记形状的 `json_each(...)` 分享子句；
- UPDATE/DELETE 必须在 WHERE 约束目标表；INSERT 必须显式写租户列且值 = `:__tenantScope`；
- 租户列与字面量比较一律违规（禁止绕过 scope 注入）。
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

import sqlglot
from sqlglot import exp

from neurova.core.tenant_scope import TENANT_SCOPE_PARAM, TENANT_SHARE_PARAM
from neurova.core.tenant_registry import (
    BUILTIN_TABLE_FUNCTIONS,
    TENANT_TABLE_REGISTRY,
    TableScopeSpec,
    TableTenancy,
    getTableSpec,
    normalizeTableName,
)

_REGISTRY = Dict[str, TableScopeSpec]

_TRANSACTION_COMMAND_RE = re.compile(
    r"^\s*(begin|commit|end|rollback|savepoint|release|vacuum|analyze)\b", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class TenantSqlViolation:
    code: str
    message: str
    table: str = ""


def _violation(code: str, message: str, table: str = "") -> TenantSqlViolation:
    return TenantSqlViolation(code=code, message=message, table=table)


def _placeholderIs(expr: exp.Expression, name: str) -> bool:
    if not isinstance(expr, exp.Placeholder):
        return False
    raw = getattr(expr, "name", None)
    return raw == name or getattr(expr, "this", None) == name


def _unwrap(expr: Optional[exp.Expression]) -> Optional[exp.Expression]:
    while isinstance(expr, (exp.Paren, exp.Where)):
        expr = expr.this
    return expr


def _columnRefsTenant(
    expr: Optional[exp.Expression],
    *,
    spec: TableScopeSpec,
    aliases: Set[str],
    allowUnqualified: bool,
) -> bool:
    expr = _unwrap(expr)
    if not isinstance(expr, exp.Column):
        return False
    if str(expr.name or "").lower() != spec.column.lower():
        return False
    qualifier = str(expr.table or "").lower()
    if not qualifier:
        return allowUnqualified
    return qualifier in aliases


def _tenantPredicateMatches(
    expr: Optional[exp.Expression],
    *,
    spec: TableScopeSpec,
    aliases: Set[str],
    allowUnqualified: bool,
) -> bool:
    """判断表达式是否是 `alias.<column> = :__tenantScope`（两侧都可）。"""
    expr = _unwrap(expr)
    if not isinstance(expr, exp.EQ):
        return False
    left, right = expr.this, expr.expression
    if _placeholderIs(right, TENANT_SCOPE_PARAM) and _columnRefsTenant(
        left, spec=spec, aliases=aliases, allowUnqualified=allowUnqualified
    ):
        return True
    if _placeholderIs(left, TENANT_SCOPE_PARAM) and _columnRefsTenant(
        right, spec=spec, aliases=aliases, allowUnqualified=allowUnqualified
    ):
        return True
    return False


def _shareClauseMatches(
    expr: Optional[exp.Expression],
    *,
    spec: TableScopeSpec,
    aliases: Set[str],
) -> bool:
    """登记形状：`EXISTS (SELECT 1 FROM json_each(<alias>.<shareColumn>) WHERE value = :__tenantShareSegment)`。"""
    expr = _unwrap(expr)
    if not isinstance(expr, exp.Exists) or not spec.shareColumn:
        return False
    inner = expr.this
    if not isinstance(inner, exp.Expression):
        return False
    # 1) json_each(<alias>.<shareColumn>) 存在且列引用指向本表别名
    foundJsonEach = False
    for fn in inner.find_all(exp.Anonymous):
        if str(fn.name or "").lower() != "json_each":
            continue
        for arg in fn.expressions:
            col = _unwrap(arg)
            if not isinstance(col, exp.Column):
                continue
            if str(col.name or "").lower() != spec.shareColumn.lower():
                continue
            qualifier = str(col.table or "").lower()
            if qualifier and qualifier in aliases:
                foundJsonEach = True
    if not foundJsonEach:
        return False
    # 2) 子查询里必须有 value = :__tenantShareSegment
    for eq in inner.find_all(exp.EQ):
        left, right = _unwrap(eq.this), _unwrap(eq.expression)
        if isinstance(left, exp.Column) and str(left.name or "").lower() == "value" and _placeholderIs(
            right, TENANT_SHARE_PARAM
        ):
            return True
        if isinstance(right, exp.Column) and str(right.name or "").lower() == "value" and _placeholderIs(
            left, TENANT_SHARE_PARAM
        ):
            return True
    return False


def _constraintSatisfied(
    expr: Optional[exp.Expression],
    *,
    spec: TableScopeSpec,
    aliases: Set[str],
    allowUnqualified: bool,
    allowShareRead: bool,
) -> bool:
    """结构化判定：AND 任一子项满足即满足；OR 每个分支都必须满足；其余不信任。"""
    expr = _unwrap(expr)
    if expr is None:
        return False
    if _tenantPredicateMatches(expr, spec=spec, aliases=aliases, allowUnqualified=allowUnqualified):
        return True
    if allowShareRead and _shareClauseMatches(expr, spec=spec, aliases=aliases):
        return True
    if isinstance(expr, exp.And):
        return _constraintSatisfied(
            expr.this,
            spec=spec,
            aliases=aliases,
            allowUnqualified=allowUnqualified,
            allowShareRead=allowShareRead,
        ) or _constraintSatisfied(
            expr.expression,
            spec=spec,
            aliases=aliases,
            allowUnqualified=allowUnqualified,
            allowShareRead=allowShareRead,
        )
    if isinstance(expr, exp.Or):
        return _constraintSatisfied(
            expr.this,
            spec=spec,
            aliases=aliases,
            allowUnqualified=allowUnqualified,
            allowShareRead=allowShareRead,
        ) and _constraintSatisfied(
            expr.expression,
            spec=spec,
            aliases=aliases,
            allowUnqualified=allowUnqualified,
            allowShareRead=allowShareRead,
        )
    return False


def _cteNames(stmt: exp.Expression) -> Set[str]:
    names: Set[str] = set()
    for cte in stmt.find_all(exp.CTE):
        alias = str(getattr(cte, "alias_or_name", "") or "").lower()
        if alias:
            names.add(alias)
    return names


def _asTableName(table: exp.Table) -> Tuple[Optional[str], Optional[str]]:
    """返回 (表名, 违规函数名)。json_each 等内建表值函数返回 (None, None)。"""
    if isinstance(table.this, exp.Anonymous):
        fnName = str(table.this.name or "").lower()
        if fnName in BUILTIN_TABLE_FUNCTIONS:
            return None, None
        return None, table.this.name
    name = str(table.name or "").strip()
    if not name:
        return None, None
    return name, None


def _tableAliases(table: exp.Table) -> Set[str]:
    aliases: Set[str] = set()
    name = str(table.name or "").lower()
    if name:
        aliases.add(name)
    alias = str(getattr(table, "alias_or_name", "") or "").lower()
    if alias:
        aliases.add(alias)
    return aliases


def _directTables(select: exp.Select) -> List[Tuple[exp.Table, Optional[exp.Expression]]]:
    """本 SELECT 直接 FROM/JOIN 的表（不下降到子查询）；附带该表可用的 ON 条件。"""
    out: List[Tuple[exp.Table, Optional[exp.Expression]]] = []
    fromNode = select.args.get("from_") or select.args.get("from")
    if fromNode is not None:
        fromThis = getattr(fromNode, "this", fromNode)
        if isinstance(fromThis, exp.Table):
            out.append((fromThis, None))
    for join in select.args.get("joins") or []:
        joinThis = getattr(join, "this", None)
        if isinstance(joinThis, exp.Table):
            onExpr = join.args.get("on")
            out.append((joinThis, onExpr if isinstance(onExpr, exp.Expression) else None))
    return out


def _scopedTablesInSelect(
    select: exp.Select,
    cteNames: Set[str],
    registry: _REGISTRY,
) -> List[Tuple[exp.Table, TableScopeSpec, Optional[exp.Expression]]]:
    """本 SELECT 直接 FROM/JOIN 的 SCOPED 表（不下降到子查询）。"""
    out: List[Tuple[exp.Table, TableScopeSpec, Optional[exp.Expression]]] = []
    for table, onExpr in _directTables(select):
        name, _badFunction = _asTableName(table)
        if not name:
            continue
        if normalizeTableName(name) in cteNames:
            continue
        spec = getTableSpec(name, registry=registry)
        if spec is not None and spec.tenancy is TableTenancy.SCOPED:
            out.append((table, spec, onExpr))
    return out


def _validateScopedReference(
    table: exp.Table,
    spec: TableScopeSpec,
    *,
    condition: Optional[exp.Expression],
    allowUnqualified: bool,
    allowShareRead: bool,
    violations: List[TenantSqlViolation],
) -> None:
    if condition is None:
        violations.append(
            _violation(
                "missing_tenant_predicate",
                "SCOPED 表 %s 缺少租户谓词" % table.name,
                spec.table,
            )
        )
        return
    aliases = _tableAliases(table)
    if not _constraintSatisfied(
        condition,
        spec=spec,
        aliases=aliases,
        allowUnqualified=allowUnqualified,
        allowShareRead=allowShareRead,
    ):
        violations.append(
            _violation(
                "missing_tenant_predicate",
                "SCOPED 表 %s 的 WHERE/ON 未证明含 %s.%s = :%s 约束"
                % (table.name, table.alias_or_name, spec.column, TENANT_SCOPE_PARAM),
                spec.table,
            )
        )


def _unknownOrPending(
    name: str,
    *,
    registry: _REGISTRY,
    violations: List[TenantSqlViolation],
) -> Optional[TableScopeSpec]:
    spec = getTableSpec(name, registry=registry)
    if spec is None:
        violations.append(_violation("unknown_table", "表 %s 未在租户表注册表登记" % name, name))
        return None
    if spec.tenancy is TableTenancy.PENDING:
        violations.append(
            _violation("pending_table", "表 %s 处于 PENDING 迁移期，禁止走严格路径（%s）" % (name, spec.reason), name)
        )
        return None
    return spec


def _checkSelect(
    select: exp.Select,
    *,
    cteNames: Set[str],
    registry: _REGISTRY,
    violations: List[TenantSqlViolation],
) -> None:
    scoped = _scopedTablesInSelect(select, cteNames, registry)
    # 非 scoped 的表仍需登记（GLOBAL 放行、unknown/PENDING 违规）
    allTables: List[Tuple[exp.Table, Optional[exp.Expression]]] = _directTables(select)
    for table, _on in allTables:
        name, badFunction = _asTableName(table)
        if badFunction:
            violations.append(
                _violation("unknown_table", "未登记的表值函数 %s（可能绕过租户审计）" % badFunction, badFunction)
            )
            continue
        if not name or normalizeTableName(name) in cteNames:
            continue
        _unknownOrPending(name, registry=registry, violations=violations)

    whereExpr = select.args.get("where")
    whereCond = whereExpr.this if isinstance(whereExpr, exp.Where) else whereExpr
    allowUnqualified = len(scoped) <= 1
    for table, spec, onExpr in scoped:
        condition = whereCond
        if onExpr is not None:
            condition = exp.And(this=condition, expression=onExpr) if condition is not None else onExpr
        _validateScopedReference(
            table,
            spec,
            condition=condition,
            allowUnqualified=allowUnqualified,
            allowShareRead=True,
            violations=violations,
        )


def _checkInsert(
    stmt: exp.Insert,
    *,
    registry: _REGISTRY,
    violations: List[TenantSqlViolation],
) -> None:
    target = stmt.this
    if not isinstance(target, exp.Schema):
        # sqlglot 把 INSERT 目标放在 this=Schema(table, columns)；无 columns 的形态也兼容
        targetTable = target if isinstance(target, exp.Table) else None
        columns = []
    else:
        targetTable = target.this if isinstance(target.this, exp.Table) else None
        columns = list(target.expressions or [])
    if not isinstance(targetTable, exp.Table):
        return
    name, _bad = _asTableName(targetTable)
    if not name:
        return
    spec = _unknownOrPending(name, registry=registry, violations=violations)
    if spec is None or spec.tenancy is not TableTenancy.SCOPED:
        return
    colNames = [str(getattr(c, "name", "") or getattr(c, "this", "") or "").lower() for c in columns]
    if spec.column.lower() not in colNames:
        violations.append(
            _violation("missing_tenant_column", "INSERT %s 必须显式写 %s 列" % (name, spec.column), name)
        )
        return
    index = colNames.index(spec.column.lower())
    valueExpr = stmt.expression
    if isinstance(valueExpr, exp.Values):
        for row in valueExpr.expressions:
            values = list(getattr(row, "expressions", []) or [])
            value = _unwrap(values[index]) if index < len(values) else None
            if not _placeholderIs(value, TENANT_SCOPE_PARAM):
                violations.append(
                    _violation(
                        "invalid_tenant_value",
                        "INSERT %s 的 %s 值必须是 :%s（禁止字面量/省略）" % (name, spec.column, TENANT_SCOPE_PARAM),
                        name,
                    )
                )
                return
    elif isinstance(valueExpr, exp.Select):
        projections = list(valueExpr.expressions or [])
        value = _unwrap(projections[index]) if index < len(projections) else None
        if not _placeholderIs(value, TENANT_SCOPE_PARAM):
            violations.append(
                _violation(
                    "insert_select_review_required",
                    "INSERT ... SELECT 写 %s 时投影必须显式 :%s" % (spec.column, TENANT_SCOPE_PARAM),
                    name,
                )
            )
    else:
        violations.append(
            _violation("invalid_tenant_value", "INSERT %s 的值形态无法证明含 :%s" % (name, TENANT_SCOPE_PARAM), name)
        )


def _checkMutation(
    stmt: exp.Expression,
    *,
    registry: _REGISTRY,
    violations: List[TenantSqlViolation],
) -> None:
    target = stmt.this
    if not isinstance(target, exp.Table):
        return
    name, _bad = _asTableName(target)
    if not name:
        return
    spec = _unknownOrPending(name, registry=registry, violations=violations)
    if spec is None or spec.tenancy is not TableTenancy.SCOPED:
        return
    whereExpr = stmt.args.get("where")
    whereCond = whereExpr.this if isinstance(whereExpr, exp.Where) else whereExpr
    _validateScopedReference(
        target,
        spec,
        condition=whereCond,
        allowUnqualified=True,
        allowShareRead=False,
        violations=violations,
    )


def _auditMessage(
    sql: str,
    *,
    registry: _REGISTRY,
    allowSchemaStatements: bool,
) -> Tuple[TenantSqlViolation, ...]:
    raw = str(sql or "").strip()
    if not raw:
        return (_violation("empty_sql", "空 SQL"),)
    try:
        statements = sqlglot.parse(raw, read="sqlite")
    except Exception as exc:  # noqa: BLE001 - 解析失败本身就是 fail-closed 违规
        return (_violation("unparsable_sql", "SQL 解析失败: %s" % type(exc).__name__),)
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        return (_violation("multiple_statements", "只允许单条 SQL（实际 %d 条）" % len(statements)),)
    stmt = statements[0]
    violations: List[TenantSqlViolation] = []

    if isinstance(stmt, exp.Pragma):
        return ()
    if isinstance(stmt, exp.Command):
        if _TRANSACTION_COMMAND_RE.match(raw):
            return ()
        return (_violation("unsupported_statement", "不支持的语句类型 Command"),)
    if isinstance(stmt, (exp.Create, exp.Alter, exp.Drop)):
        if allowSchemaStatements:
            return ()
        return (_violation("schema_statement", "DDL 仅允许在 schema/migration 拥有者模块执行"),)

    cteNames = _cteNames(stmt)
    if isinstance(stmt, exp.Select):
        for select in [s for s in stmt.find_all(exp.Select) if isinstance(s, exp.Select)]:
            _checkSelect(select, cteNames=cteNames, registry=registry, violations=violations)
        return tuple(violations)
    if isinstance(stmt, exp.Insert):
        _checkInsert(stmt, registry=registry, violations=violations)
        for select in [s for s in stmt.find_all(exp.Select) if isinstance(s, exp.Select)]:
            _checkSelect(select, cteNames=cteNames, registry=registry, violations=violations)
        return tuple(violations)
    if isinstance(stmt, (exp.Update, exp.Delete)):
        _checkMutation(stmt, registry=registry, violations=violations)
        for select in [s for s in stmt.find_all(exp.Select) if isinstance(s, exp.Select)]:
            _checkSelect(select, cteNames=cteNames, registry=registry, violations=violations)
        return tuple(violations)
    if isinstance(stmt, exp.Union):
        for select in [s for s in stmt.find_all(exp.Select) if isinstance(s, exp.Select)]:
            _checkSelect(select, cteNames=cteNames, registry=registry, violations=violations)
        return tuple(violations)
    return (_violation("unsupported_statement", "不支持的语句类型 %s" % type(stmt).__name__),)


@functools.lru_cache(maxsize=4096)
def _auditDefaultCached(sql: str) -> Tuple[TenantSqlViolation, ...]:
    return _auditMessage(sql, registry=TENANT_TABLE_REGISTRY, allowSchemaStatements=False)


def auditTenantSql(
    sql: str,
    *,
    registry: Optional[_REGISTRY] = None,
    allowSchemaStatements: bool = False,
) -> Tuple[TenantSqlViolation, ...]:
    """审计单条 SQL 是否满足租户约束；返回违规元组（空 = 通过）。纯函数（缓存默认注册表）。"""
    if registry is None and not allowSchemaStatements:
        return _auditDefaultCached(str(sql or ""))
    return _auditMessage(
        str(sql or ""),
        registry=TENANT_TABLE_REGISTRY if registry is None else registry,
        allowSchemaStatements=allowSchemaStatements,
    )


def clearAuditCache() -> None:
    """测试/动态注册表场景清理默认缓存。"""
    _auditDefaultCached.cache_clear()