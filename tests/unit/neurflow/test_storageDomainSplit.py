# -*- coding: utf-8 -*-
"""Neurflow 存储层领域拆分守卫（E-26 巨型文件治理）。

目标：`storage.py` 只保留稳定的 `NeurflowStorage` 组合门面；连接/建表/迁移归
base，工作流 CRUD、版本快照、触发器/投递、节点定义、执行/检查点、Agent、
店铺连接各自成为独立 mixin 模块；所有原有方法仍可从 `NeurflowStorage` 调用，
且领域模块之间不得互相 import（防止拆完又长回网状耦合）。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "neurova" / "collaboration" / "neurflow"
DOMAINS = PACKAGE / "storage_domains"
FACADE = PACKAGE / "storage.py"

EXPECTED_DOMAINS = {
    "base.py": (
        "NeurflowStorageBase",
        {
            "__init__",
            "_init_db",
            "_create_tables",
            "_migrate_legacy_columns",
            "_migrate_node_definitions_columns",
            "close",
            "get_statistics",
        },
    ),
    "workflows.py": (
        "WorkflowStorageMixin",
        {
            "_backfill_workflow_user_ids",
            "save_workflow",
            "get_workflow",
            "getWorkflowAtVersion",
            "delete_workflow",
            "find_subflow_references",
            "_readScopeClause",
            "list_workflows",
            "list_templates",
            "search_workflows",
            "_row_to_workflow",
        },
    ),
    "workflow_versions.py": (
        "WorkflowVersionStorageMixin",
        {
            "_workflow_fingerprint",
            "_record_version_if_changed",
            "list_workflow_versions",
            "get_workflow_version_number",
            "rollback_workflow",
            "_rowFingerprint",
            "_safeVersionFromRow",
            "getSafeVersion",
            "setSafeVersion",
            "ensureSafeVersion",
            "_backfill_workflow_safe_versions",
        },
    ),
    "triggers.py": (
        "TriggerStorageMixin",
        {
            "hash_trigger_secret",
            "save_trigger",
            "get_trigger",
            "list_triggers_by_workflow",
            "list_enabled_triggers",
            "delete_trigger",
            "save_delivery",
            "get_delivery",
            "list_failed_deliveries",
            "update_delivery_retry",
            "list_deliveries",
            "_row_to_trigger",
        },
    ),
    "nodes.py": (
        "NodeStorageMixin",
        {
            "save_node_definition",
            "get_node_definition",
            "delete_node_definition",
            "list_node_definitions",
            "_row_to_node_definition",
            "save_node_version",
            "list_node_versions",
        },
    ),
    "executions.py": (
        "ExecutionStorageMixin",
        {
            "save_checkpoint",
            "get_checkpoint",
            "list_checkpoints",
            "_row_to_checkpoint",
            "save_execution",
            "get_execution",
            "list_executions",
            "_row_to_execution",
        },
    ),
    "agents.py": (
        "AgentStorageMixin",
        {
            "save_agent",
            "get_agent",
            "list_agents",
            "delete_agent",
            "_row_to_agent",
        },
    ),
    "store_connections.py": (
        "StoreConnectionStorageMixin",
        {
            "save_store_connection",
            "get_store_connection",
            "delete_store_connection",
            "list_store_connections",
            "_row_to_store_connection",
        },
    ),
}


def _classMethods(path: Path) -> tuple[str, set[str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            return node.name, {
                item.name for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    raise AssertionError(f"{path} 没有类定义")


def testFacadeIsThinCompositionRoot():
    assert FACADE.is_file(), "NeurflowStorage 门面文件缺失"
    source = FACADE.read_text(encoding="utf-8")
    line_count = len(source.splitlines())
    assert line_count <= 140, (
        f"storage.py 仍 {line_count} 行——领域拆分后门面只应保留组合与导出"
    )
    tree = ast.parse(source)
    cls = next(
        (node for node in tree.body
         if isinstance(node, ast.ClassDef) and node.name == "NeurflowStorage"),
        None,
    )
    assert cls is not None, "storage.py 未定义 NeurflowStorage"
    bases = {ast.unparse(base) for base in cls.bases}
    expected_bases = {cls_name for cls_name, _methods in EXPECTED_DOMAINS.values()}
    missing = expected_bases - bases
    assert not missing, f"NeurflowStorage 未组合领域 mixin: {sorted(missing)}"


def testDomainMixinsOwnExpectedMethodsWithoutDuplicates():
    assert DOMAINS.is_dir(), "缺少 storage_domains 领域包"
    seen: dict[str, str] = {}
    for filename, (className, expectedMethods) in EXPECTED_DOMAINS.items():
        path = DOMAINS / filename
        assert path.is_file(), f"缺少领域模块 {filename}"
        domainLines = len(path.read_text(encoding="utf-8").splitlines())
        assert domainLines <= 600, f"{filename} 已达 {domainLines} 行，领域模块不得再长成巨型文件"
        actualClass, methods = _classMethods(path)
        assert actualClass == className, f"{filename} 类名应为 {className}，实际 {actualClass}"
        missing = expectedMethods - methods
        assert not missing, f"{filename} 缺少方法: {sorted(missing)}"
        for method in methods:
            previous = seen.get(method)
            assert previous is None, (
                f"方法 {method} 同时定义在 {previous} 和 {filename}（领域职责重叠）"
            )
            seen[method] = filename


def testDomainModulesStayIndependentAndFacadeRetainsPublicApi():
    for filename in EXPECTED_DOMAINS:
        source = (DOMAINS / filename).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level > 0:
                assert node.module not in {
                    "storage", "storage_domains"
                }, f"{filename} 反向依赖门面或领域包根: {ast.unparse(node)}"

    from neurova.collaboration.neurflow.storage import NeurflowStorage

    publicMethods = (
        "save_workflow",
        "get_workflow",
        "list_workflows",
        "list_templates",
        "search_workflows",
        "delete_workflow",
        "find_subflow_references",
        "getWorkflowAtVersion",
        "list_workflow_versions",
        "rollback_workflow",
        "getSafeVersion",
        "setSafeVersion",
        "ensureSafeVersion",
        "hash_trigger_secret",
        "save_trigger",
        "get_trigger",
        "list_triggers_by_workflow",
        "list_enabled_triggers",
        "delete_trigger",
        "save_delivery",
        "get_delivery",
        "list_failed_deliveries",
        "update_delivery_retry",
        "list_deliveries",
        "save_node_definition",
        "get_node_definition",
        "delete_node_definition",
        "list_node_definitions",
        "save_node_version",
        "list_node_versions",
        "save_checkpoint",
        "get_checkpoint",
        "list_checkpoints",
        "save_execution",
        "get_execution",
        "list_executions",
        "save_agent",
        "get_agent",
        "list_agents",
        "delete_agent",
        "save_store_connection",
        "get_store_connection",
        "delete_store_connection",
        "list_store_connections",
        "get_statistics",
        "close",
    )
    missing = [name for name in publicMethods if not callable(getattr(NeurflowStorage, name, None))]
    assert not missing, f"拆分后 NeurflowStorage 丢失公开方法: {missing}"
    for retired in ("search_node_definitions", "cleanup_old_executions"):
        assert not hasattr(NeurflowStorage, retired), (
            f"仅测试专用方法 {retired} 在拆分后复活"
        )
