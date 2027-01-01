# -*- coding: utf-8 -*-
"""租户 SQL 审计纯函数正反例（specs/2026-12-31 §4.2.2/§6.4，Batch 0）。"""

from __future__ import annotations

from neurova.core.tenant_registry import TableScopeSpec, TableTenancy
from neurova.core.tenant_scope import tenantSqlReadClause
from neurova.core.tenant_sql_audit import auditTenantSql

REG = {
    "items": TableScopeSpec(table="items", tenancy=TableTenancy.SCOPED),
    "items_share": TableScopeSpec(
        table="items_share", tenancy=TableTenancy.SCOPED, shareColumn="shared_with_json"
    ),
    "global_log": TableScopeSpec(table="global_log", tenancy=TableTenancy.GLOBAL, reason="全局审计日志"),
    "legacy_rows": TableScopeSpec(table="legacy_rows", tenancy=TableTenancy.PENDING, reason="待回填"),
}


def codes(sql, **kwargs):
    return [v.code for v in auditTenantSql(sql, registry=REG, **kwargs)]


def test_selectWithTenantPredicatePasses():
    assert codes("SELECT * FROM items WHERE tenant_id = :__tenantScope") == []
    assert codes("SELECT * FROM items i WHERE i.tenant_id = :__tenantScope AND i.a = :a") == []
    assert codes("SELECT tenant_id FROM items WHERE :__tenantScope = items.tenant_id") == []


def test_selectWithoutTenantPredicateFails():
    assert codes("SELECT * FROM items") == ["missing_tenant_predicate"]
    assert codes("SELECT * FROM items WHERE a = :a") == ["missing_tenant_predicate"]


def test_literalTenantPredicateIsRejected():
    assert codes("SELECT * FROM items WHERE tenant_id = 't1'") == ["missing_tenant_predicate"]


def test_orBypassIsRejected():
    assert codes("SELECT * FROM items WHERE tenant_id = :__tenantScope OR 1 = 1") == [
        "missing_tenant_predicate"
    ]
    assert codes(
        "SELECT * FROM items WHERE (tenant_id = :__tenantScope OR a = :a) AND b = :b"
    ) == ["missing_tenant_predicate"]


def test_shareClauseOnlyAllowedForRegisteredShareColumn():
    sqlShare = "SELECT d.id FROM items_share d WHERE " + tenantSqlReadClause("d")
    assert codes(sqlShare) == []

    # 未登记 shareColumn 的表不允许该分享子句
    sqlNoShare = "SELECT i.id FROM items i WHERE (%s OR %s)" % (
        "i.tenant_id = :__tenantScope",
        "EXISTS (SELECT 1 FROM json_each(i.shared_with_json) WHERE value = :__tenantShareSegment)",
    )
    assert codes(sqlNoShare) == ["missing_tenant_predicate"]
    # 只有分享子句也是受约束的租户读（只可见显式分享给本租户的行）
    assert codes(
        "SELECT d.id FROM items_share d WHERE EXISTS"
        " (SELECT 1 FROM json_each(d.shared_with_json) WHERE value = :__tenantShareSegment)"
    ) == []


def test_crossTableJoinRequiresEveryScopedTableFiltered():
    ok = (
        "SELECT * FROM items a JOIN items b ON a.parent_id = b.id "
        "WHERE a.tenant_id = :__tenantScope AND b.tenant_id = :__tenantScope"
    )
    assert codes(ok) == []
    bad = (
        "SELECT * FROM items a JOIN items b ON a.parent_id = b.id "
        "WHERE a.tenant_id = :__tenantScope"
    )
    assert codes(bad) == ["missing_tenant_predicate"]
    # unqualified 在多表下不够（两个租户表各记一条缺失）
    badUnqualified = (
        "SELECT * FROM items a JOIN items b ON a.parent_id = b.id "
        "WHERE tenant_id = :__tenantScope"
    )
    unqualifiedCodes = codes(badUnqualified)
    assert unqualifiedCodes == ["missing_tenant_predicate", "missing_tenant_predicate"]


def test_joinOnPredicateIsAccepted():
    ok = (
        "SELECT * FROM items a LEFT JOIN items b ON a.parent_id = b.id "
        "AND b.tenant_id = :__tenantScope WHERE a.tenant_id = :__tenantScope"
    )
    assert codes(ok) == []


def test_cteAndSubqueryBasesAreAudited():
    ok = (
        "WITH x AS (SELECT * FROM items WHERE tenant_id = :__tenantScope) "
        "SELECT * FROM x"
    )
    assert codes(ok) == []
    bad = "WITH x AS (SELECT * FROM items) SELECT * FROM x"
    assert codes(bad) == ["missing_tenant_predicate"]
    badSub = "SELECT * FROM items a WHERE a.id IN (SELECT id FROM items b)"
    assert codes(badSub) == ["missing_tenant_predicate", "missing_tenant_predicate"]


def test_unknownAndPendingTablesFailClosed():
    assert codes("SELECT * FROM mystery") == ["unknown_table"]
    assert codes("SELECT * FROM legacy_rows WHERE tenant_id = :__tenantScope") == ["pending_table"]


def test_globalTablePassesWithoutTenantPredicate():
    assert codes("SELECT * FROM global_log WHERE id = :id") == []
    assert codes("INSERT INTO global_log (id, msg) VALUES (:id, :msg)") == []


def test_insertRequiresExplicitTenantColumnAndPlaceholder():
    assert codes("INSERT INTO items (tenant_id, name) VALUES (:__tenantScope, :name)") == []
    assert codes("INSERT INTO items (name) VALUES (:name)") == ["missing_tenant_column"]
    assert codes("INSERT INTO items (tenant_id, name) VALUES ('t1', :name)") == [
        "invalid_tenant_value"
    ]
    assert codes(
        "INSERT INTO items (name, tenant_id) SELECT :name, :__tenantScope"
    ) == []
    assert codes(
        "INSERT INTO items (name, tenant_id) SELECT :name, 't1'"
    ) == ["insert_select_review_required"]


def test_updateAndDeleteRequireTenantPredicate():
    assert codes("UPDATE items SET name = :name WHERE id = :id AND tenant_id = :__tenantScope") == []
    assert codes("UPDATE items SET name = :name WHERE id = :id") == ["missing_tenant_predicate"]
    assert codes("DELETE FROM items WHERE id = :id") == ["missing_tenant_predicate"]
    assert codes("DELETE FROM items WHERE id = :id AND tenant_id = :__tenantScope") == []


def test_unsupportedAndMalformedStatementsFailClosed():
    assert codes("") == ["empty_sql"]
    assert codes("SELECT 1; SELECT 2") == ["multiple_statements"]
    assert codes("PRAGMA journal_mode=WAL") == []
    assert codes("SAVEPOINT s1") == []
    assert codes("CREATE TABLE x (id TEXT)") == ["schema_statement"]
    assert codes("CREATE TABLE x (id TEXT)", allowSchemaStatements=True) == []
    assert codes("NOT VALID SQL (((")[0] in ("unparsable_sql", "unsupported_statement")


def test_ontologyTenantTablesAreRegisteredScoped():
    from neurova.core.tenant_registry import TableTenancy, getTableSpec

    tables = (
        "ontology_actions", "ontology_artifacts", "ontology_change_log",
        "ontology_decisions", "ontology_decision_links", "ontology_functions",
        "ontology_answerability_misses", "ontology_relation_candidates",
        "ontology_schema_suggestions", "ontology_shapes", "ontology_simulations",
        "ontology_state_machines", "ontology_chunk_strategies",
        "ontology_communities", "ontology_query_history",
        "ontology_catalog_tables", "ontology_catalog_columns",
        "ontology_terms_t25", "ontology_rules_t25",
    )
    for table in tables:
        spec = getTableSpec(table)
        assert spec is not None and spec.tenancy is TableTenancy.SCOPED, (
            "本体租户表 %s 未入 SCOPED 注册表" % table
        )
        assert auditTenantSql("SELECT * FROM %s" % table)[0].code == "missing_tenant_predicate"
        assert auditTenantSql(
            "SELECT * FROM %s WHERE tenant_id = :__tenantScope" % table
        ) == ()


def test_defaultRegistryUsesRealKnownTables():
    # knowledge_fts_docs 登记了 shareColumn；knowledge_facts 是 SCOPED
    sql = (
        "SELECT d.doc_id FROM knowledge_fts_docs d WHERE " + tenantSqlReadClause("d")
    )
    assert auditTenantSql(sql) == ()
    assert auditTenantSql("SELECT * FROM knowledge_facts WHERE tenant_id = :__tenantScope") == ()
    assert auditTenantSql("SELECT * FROM knowledge_facts")[0].code == "missing_tenant_predicate"
    assert auditTenantSql("SELECT * FROM users WHERE id = :id") == ()
    assert auditTenantSql("SELECT * FROM agent_runs")[0].code == "missing_tenant_predicate"
    from neurova.core.tenant_registry import (
        TENANT_TABLE_REGISTRY,
        TableScopeSpec,
        TableTenancy,
    )

    pending_registry = dict(
        TENANT_TABLE_REGISTRY,
        legacy_pending=TableScopeSpec(
            table="legacy_pending", tenancy=TableTenancy.PENDING, reason="迁移期样例"
        ),
    )
    assert (
        auditTenantSql("SELECT * FROM legacy_pending", registry=pending_registry)[0].code
        == "pending_table"
    )