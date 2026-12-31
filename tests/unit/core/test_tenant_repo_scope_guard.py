# -*- coding: utf-8 -*-
"""仓储作用域构造契约守卫（specs/2026-12-31 §4.3/§6.3，Batch 0 结构面）。

Batch 0 先钉住新基类的构造契约（必传 TenantScope、无默认值、无跨租户变体、审计纯函数
不触库）；"业务模块不得直连存储引擎"的 importer allowlist 随第一批 scoped 仓储
（Batch 3 KnowledgeFactRepository）落地时启用（届时才有可迁移对象）。
"""

from __future__ import annotations

import ast
from pathlib import Path

from neurova.core.ast_scan import parseSource

REPO = Path(__file__).resolve().parents[3]


def _classDef(rel: str, className: str) -> ast.ClassDef:
    tree = parseSource((REPO / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == className:
            return node
    raise AssertionError("找不到类 %s @ %s" % (className, rel))


def _kwonlyArgs(node: ast.ClassDef, method: str = "__init__") -> dict:
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == method:
            return {arg.arg: arg for arg in item.args.kwonlyargs}
    raise AssertionError("找不到方法 %s.%s" % (node.name, method))


def _hasNoDefault(cls: ast.ClassDef, kwName: str) -> bool:
    for item in cls.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "__init__":
            names = [a.arg for a in item.args.kwonlyargs]
            index = names.index(kwName)
            return item.args.kw_defaults[index] is None
    return False


def test_tenantScopedRepositoryRequiresKeywordOnlyScopeWithoutDefault():
    cls = _classDef("neurova/core/tenant_repository.py", "TenantScopedRepository")
    args = _kwonlyArgs(cls)
    assert "scope" in args, "TenantScopedRepository.__init__ 必须含 keyword-only scope 参数"
    annotation = ast.unparse(args["scope"].annotation) if args["scope"].annotation else ""
    assert annotation == "TenantScope", annotation
    assert _hasNoDefault(cls, "scope"), "scope 不允许有默认值"


def test_tenantConnectionAndBuilderRequireBoundScopeInputs():
    connCls = _classDef("neurova/core/tenant_db.py", "TenantConnection")
    connArgs = _kwonlyArgs(connCls)
    assert "scope" in connArgs
    assert "TenantScope" in ast.unparse(connArgs["scope"].annotation or ast.Name(id=""))
    assert _hasNoDefault(connCls, "scope")

    builderCls = _classDef("neurova/core/tenant_db.py", "TenantQueryBuilder")
    builderArgs = _kwonlyArgs(builderCls)
    assert "table" in builderArgs
    init = next(
        item
        for item in builderCls.body
        if isinstance(item, ast.FunctionDef) and item.name == "__init__"
    )
    positionalAnnotations = {
        ast.unparse(arg.annotation) for arg in init.args.args if arg.annotation is not None
    }
    assert "TenantConnection" in positionalAnnotations


def test_tenantScopeExposesNoCrossTenantFactory():
    tree = parseSource((REPO / "neurova/core/tenant_scope.py").read_text(encoding="utf-8"))
    cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "TenantScope")
    methods = {n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert not {"all", "allTenants", "system", "crossTenant"} & methods


def test_sqlAuditModuleIsPureNoSqliteImport():
    tree = parseSource((REPO / "neurova/core/tenant_sql_audit.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert "sqlite3" not in imported
    assert "neurova.knowledge" not in imported  # 纯审计不触业务层