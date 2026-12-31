# -*- coding: utf-8 -*-
"""TenantScope 值对象契约测试（specs/2026-12-31 §4.1，Batch 0）。"""

from __future__ import annotations

import dataclasses

import pytest

from neurova.core.tenant_scope import (
    DEFAULT_TENANT,
    TENANT_SCOPE_PARAM,
    TENANT_SHARE_PARAM,
    TenantOrigin,
    TenantScope,
    TenantScopeError,
    requireTenant,
    tenantSqlPredicate,
    tenantSqlReadClause,
    tenant_sql_where,
)


def test_tenantScopeRequiresNonEmptyTenant():
    with pytest.raises(TenantScopeError):
        TenantScope("")
    with pytest.raises(TenantScopeError):
        TenantScope("   ")
    with pytest.raises(TenantScopeError):
        TenantScope(None)  # type: ignore[arg-type]


def test_tenantScopeStripsAndIsFrozen():
    scope = TenantScope("  dept-a  ")
    assert scope.tenantId == "dept-a"
    assert scope.origin is TenantOrigin.USER
    with pytest.raises(dataclasses.FrozenInstanceError):
        scope.tenantId = "dept-b"  # type: ignore[misc]


def test_tenantScopeHasNoCrossTenantVariant():
    assert not hasattr(TenantScope, "all")
    assert not hasattr(TenantScope, "systemAll")
    scope = TenantScope("t1", TenantOrigin.SYSTEM)
    assert scope.tenantId == "t1"
    assert scope.isDefault is False
    assert TenantScope(DEFAULT_TENANT).isDefault is True


def test_fromIdentityPreservesLegacyDefaultSemantics():
    assert TenantScope.fromIdentity(None).tenantId == "default"
    assert TenantScope.fromIdentity({}).tenantId == "default"
    assert TenantScope.fromIdentity({"tenant_id": ""}).tenantId == "default"
    assert TenantScope.fromIdentity({"tenant_id": "t1"}).tenantId == "t1"

    class _User:
        tenant_id = "t2"

    assert TenantScope.fromIdentity(_User(), origin=TenantOrigin.CHANNEL).tenantId == "t2"


def test_requireIsStrictAndMatchesLegacyHelper():
    assert TenantScope.require(" t1 ").tenantId == "t1"
    assert TenantScope.require("t1").origin is TenantOrigin.SYSTEM
    with pytest.raises(TenantScopeError):
        TenantScope.require("")
    # 既有 requireTenant 语义：strip 后为空抛 ValueError（TenantScopeError 为其子类）
    with pytest.raises(ValueError):
        requireTenant("  ")
    assert requireTenant(" t1 ") == "t1"


def test_matchesRowSameAsLegacyTenantMatches():
    scope = TenantScope("t1")
    assert scope.matchesRow({"tenant_id": "t1"}) is True
    assert scope.matchesRow({"tenant_id": "t2"}) is False
    assert scope.matchesRow({}) is False
    assert scope.matchesRow(None) is False
    assert TenantScope("default").matchesRow({}) is True


def test_sqlPredicateAndReadClauseUseNamedPlaceholders():
    assert tenantSqlPredicate() == "tenant_id = :%s" % TENANT_SCOPE_PARAM
    assert tenantSqlPredicate("d") == "d.tenant_id = :%s" % TENANT_SCOPE_PARAM

    clause = tenantSqlReadClause("d")
    assert "d.tenant_id = :%s" % TENANT_SCOPE_PARAM in clause
    assert "json_each(d.shared_with_json)" in clause
    assert "value = :%s" % TENANT_SHARE_PARAM in clause
    assert clause.startswith("(") and clause.endswith(")")

    custom = tenantSqlReadClause("x", "custom_share_json")
    assert "json_each(x.custom_share_json)" in custom


def test_sqlHelpersRejectIdentifierInjection():
    with pytest.raises(TenantScopeError):
        tenantSqlPredicate("d); DROP TABLE x; --")
    with pytest.raises(TenantScopeError):
        tenantSqlReadClause("d", "share col")


def test_legacyTenantSqlWhereKeptByteExact():
    assert tenant_sql_where("t1") == ("tenant_id=?", ["t1"])
    assert tenant_sql_where("t1", alias="r") == ("r.tenant_id=?", ["t1"])
    assert tenant_sql_where("") == ("", [])
    assert tenant_sql_where("   ") == ("", [])