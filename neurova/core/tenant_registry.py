# -*- coding: utf-8 -*-
"""租户表注册表（specs/2026-12-31 §4.2.1，Batch 0）。

每张在 SQL 里出现的表必须在注册表里有唯一分类：
- `SCOPED`：表带直接租户列（默认 `tenant_id`），任何 SQL 必须对它带租户约束；
- `GLOBAL`：无租户维度（schema/全局账号/分类注册表等），必须写理由；
- `PENDING`：迁移期存量（不允许走 TenantConnection），只减不增。

初始清单只登记**已核实**有 tenant_id 列/迁移的表；未登记表在审计里按 unknown_table
违规处理并进静态守卫 allowlist 基线（由生成器产出），逐批迁移后登记/销账。
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Dict, Optional


class TableTenancy(str, enum.Enum):
    SCOPED = "scoped"
    GLOBAL = "global"
    PENDING = "pending"


@dataclass(frozen=True, slots=True)
class TableScopeSpec:
    table: str
    tenancy: TableTenancy
    column: str = "tenant_id"
    shareColumn: Optional[str] = None
    reason: str = ""
    legacyEmptyTenant: bool = False

    def __post_init__(self) -> None:
        if self.tenancy in (TableTenancy.GLOBAL, TableTenancy.PENDING) and not self.reason.strip():
            raise ValueError("table_scope_reason_required:%s" % self.table)
        if self.tenancy is not TableTenancy.SCOPED and self.shareColumn:
            raise ValueError("non_scoped_table_cannot_declare_share_column:%s" % self.table)
        if self.tenancy is TableTenancy.GLOBAL and self.legacyEmptyTenant:
            raise ValueError("global_table_cannot_declare_legacy_empty_tenant:%s" % self.table)


def _scoped(
    table: str,
    *,
    shareColumn: Optional[str] = None,
    legacyEmptyTenant: bool = False,
) -> TableScopeSpec:
    return TableScopeSpec(
        table=table,
        tenancy=TableTenancy.SCOPED,
        shareColumn=shareColumn,
        legacyEmptyTenant=legacyEmptyTenant,
    )


def _global(table: str, reason: str) -> TableScopeSpec:
    return TableScopeSpec(table=table, tenancy=TableTenancy.GLOBAL, reason=reason)


# 已核实：knowledge_facts/knowledge_subjects/knowledge_fts_docs/knowledge_pack_registry
# （迁移 ALTER 与建表见 foundation/knowledge_facts.py:319/347、knowledge_fts_docs 建表、
# foundation_schema.py:109）、ontology_terms/ontology_rules（v25 复合主键迁移）。
_DEFAULT_SPECS = (
    _scoped("knowledge_facts"),
    _scoped("knowledge_subjects"),
    _scoped("knowledge_activities"),
    _scoped("knowledge_conflicts"),
    _scoped("knowledge_baselines"),
    _scoped("knowledge_fts_docs", shareColumn="shared_with_json"),
    _global(
        "knowledge_fts",
        "FTS5 虚拟倒排索引表无租户列；查询经 JOIN knowledge_fts_docs 的租户谓词/分享子句约束",
    ),
    _global(
        "knowledge_derivation_edges",
        "推导边账本主键为事实推导关系、无租户列；租户归属由 derived_fact_id join "
        "knowledge_facts 的 tenant 谓词约束（rule_engine._activeConclusionsOfRule 等）",
    ),
    _scoped("knowledge_pack_registry"),
    _scoped("ontology_terms"),
    _scoped("ontology_rules"),
    _scoped("ontology_terms_t25"),
    _scoped("ontology_rules_t25"),
    # 本体域带 tenant_id 的表（Batch 3 余量：逐表入册后本体/MCP 查询才能走
    # TenantConnection 的统一 AST 审计，不另造第二份租户口径）
    _scoped("ontology_actions"),
    _scoped("ontology_artifacts"),
    _scoped("ontology_change_log"),
    _scoped("ontology_decisions"),
    _scoped("ontology_decision_links"),
    _scoped("ontology_functions"),
    _scoped("ontology_answerability_misses"),
    _scoped("ontology_relation_candidates"),
    _scoped("ontology_schema_suggestions"),
    _scoped("ontology_shapes"),
    _scoped("ontology_simulations"),
    _scoped("ontology_state_machines"),
    _scoped("ontology_chunk_strategies"),
    _scoped("ontology_communities"),
    _scoped("ontology_query_history"),
    _scoped("ontology_catalog_tables"),
    _scoped("ontology_catalog_columns"),
    TableScopeSpec(
        table="agent_runs",
        tenancy=TableTenancy.SCOPED,
        legacyEmptyTenant=True,
        reason="v7 已回填历史空租户为 default；保留 legacyEmptyTenant 标记给仍未传租户的普通回合写入",
    ),
    _global("users", "全局账号表（tenant 归属由分组/部门解析派生，无行级租户列）"),
    _global("knowledge_categories", "受控分类注册表（全局清单，不做租户切分，见 categories_registry.py:1-11）"),
)

# 小写表名 → 规格（SQLite 标识符大小写不敏感）
TENANT_TABLE_REGISTRY: Dict[str, TableScopeSpec] = {
    spec.table.lower(): spec for spec in _DEFAULT_SPECS
}

# SQLite 内建/影子对象：不按业务租户表审计（由 TenantConnection 放行非表语句/内建表值函数）
BUILTIN_TABLE_FUNCTIONS = frozenset({"json_each", "json_tree", "pragma_table_info", "pragma_table_xinfo"})


def normalizeTableName(name: str) -> str:
    return str(name or "").strip().strip('"`[]').lower()


def getTableSpec(
    table: str,
    *,
    registry: Optional[Dict[str, TableScopeSpec]] = None,
) -> Optional[TableScopeSpec]:
    source = TENANT_TABLE_REGISTRY if registry is None else registry
    normalized = normalizeTableName(table)
    spec = source.get(normalized)
    if spec is not None:
        return spec
    # 也容忍调用方传入未归一化 key 的自定义 registry
    for key, value in source.items():
        if normalizeTableName(key) == normalized:
            return value
    return None