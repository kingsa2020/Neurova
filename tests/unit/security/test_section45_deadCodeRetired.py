# -*- coding: utf-8 -*-
"""审计 §4.5：不可达模块与零引用顶层符号退役守卫。

判据：
1. 疑似历史残余 `neurflow.workflow_evaluator` 已退役（仅测试消费，无生产入口）；
2. §4.5 高价值零引用符号在对应模块的顶层定义已删除；
3. 路由处理函数 `run_layout_migration_scan`/`layout_migration_status`/`set_agent_shared`
   是误报（@router 装配），必须保留；
4. `close_db_conn` 不再零调用：接入 `_on_shutdown` 关闭连接池（F-18 的资源回收闭环）。
"""
from __future__ import annotations

import ast
import importlib
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]


def _topLevelNames(rel: str) -> set:
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
    return names


def _methodNames(rel: str, className: str) -> set:
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == className:
            return {
                n.name for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    return set()


def testWorkflowEvaluatorModuleRetired():
    path = REPO / "neurova/collaboration/neurflow/workflow_evaluator.py"
    assert not path.exists(), "仅测试消费的 workflow_evaluator 未退役"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.collaboration.neurflow.workflow_evaluator")


RETIRED_TOP_LEVEL = {
    "neurova/agent/recall_coordinate.py": {"shadowFusionEnabled"},
    "neurova/agent/mail_outbox.py": {"resetMailOutbox"},
    "neurova/skills/hub_client.py": {
        "_github_cache_ttl", "_github_cache_get", "_github_cached", "_github_cache_set",
    },
    "neurova/core/agent_workspaces.py": {
        "ensure_agent_root_dir", "ensure_agent_workspace_dir",
        "ensure_agent_memory_dir", "iter_agent_roots",
    },
    "neurova/core/db_indexes.py": {"list_indexes"},
    "neurova/core/git_runner.py": {"GitRunner"},
    "neurova/language/models.py": {"TranslationKey"},
    "neurova/llm/interfaces/provider_interface.py": {"ChatProvider", "CompletionProvider"},
    "neurova/knowledge/guards/answer_fact_guard.py": {"FactClaim"},
    "neurova/core/data_root.py": {"nameConflictOnceFor"},
    "neurova/core/startup_manager.py": {"reset_startup_manager"},
    "neurova/sandbox/appcontainer.py": {"_sid_to_string", "get_appcontainer_sandbox"},
    "neurova/tunnel/protocol.py": {"isShortCodeShape"},
    "neurova/evolution/eval/fitness.py": {"quick_proxy_score"},
    "neurova/evolution/eval/miner.py": {"load_golden"},
    "neurova/evolution/eval/service.py": {"judgeSealedReadout"},
    "neurova/evolution/inheritance_health.py": {"markInheritanceIfEvolved"},
    "neurova/evolution/rsi/debt_ledger.py": {"debt_fields_declared"},
    "neurova/voice_engine.py": {"VoiceEngineFactory", "AutoVoiceEngine"},
    "neurova/voice_memory_bridge.py": {
        "create_voice_memory_bridge", "get_voice_memory_bridge",
        "init_voice_memory_bridge", "reset_voice_memory_bridge",
    },
    "neurova/voice_context_module.py": {"reset_voice_context_module"},
    "neurova/tts/model_downloader.py": {"_with_progress_polling", "_parse_size_hint"},
    "neurova/tts/download_service.py": {"get_download_service", "reset_download_service"},
}


@pytest.mark.parametrize("rel,retired", sorted(RETIRED_TOP_LEVEL.items()))
def testZeroRefTopLevelSymbolsRetired(rel: str, retired: set):
    remaining = retired & _topLevelNames(rel)
    assert remaining == set(), f"{rel} 仍有零引用顶层符号：{sorted(remaining)}"


def testStorageTestOnlyMethodsRetired():
    methods = _methodNames("neurova/collaboration/neurflow/storage.py", "NeurflowStorage")
    assert "search_node_definitions" not in methods
    assert "cleanup_old_executions" not in methods
    # 拆分后门面通过 mixin 组合方法，必须按真实类再判一次（防退休方法藏进领域模块复活）
    from neurova.collaboration.neurflow.storage import NeurflowStorage

    for retired in ("search_node_definitions", "cleanup_old_executions"):
        assert not hasattr(NeurflowStorage, retired), f"{retired} 在领域拆分后复活"


def testRouteHandlersFalsePositiveRetained():
    names = _topLevelNames("neurova/api/endpoints/agent.py")
    assert {"run_layout_migration_scan", "layout_migration_status", "set_agent_shared"} <= names


def testRelayEvictStaleRetired():
    assert "evictStale" not in _methodNames("neurova/relay/app.py", "RelayState")


def testCloseDbConnWiredIntoShutdown():
    src = (REPO / "neurova/api/app_lifecycle.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_on_shutdown":
            for inner in ast.walk(node):
                if isinstance(inner, ast.Name) and inner.id == "close_db_conn":
                    return
                if isinstance(inner, ast.alias) and inner.name == "close_db_conn":
                    return
    raise AssertionError("_on_shutdown 未调用 close_db_conn：连接池关停回收仍是断链")