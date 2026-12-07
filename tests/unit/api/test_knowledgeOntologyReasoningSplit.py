# -*- coding: utf-8 -*-
"""knowledge_ontology 尾部推理/质量/图查询段迁出契约（T6 第六刀）。

- 九个端点只在 `knowledge_ontology_reasoning` 定义；
- 主模块只 include 子路由，不再有同定义；
- reasoning 不反向 import 主模块（无环）。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = "neurova/api/endpoints/knowledge_ontology.py"
REASONING = "neurova/api/endpoints/knowledge_ontology_reasoning.py"

HANDLERS = (
    "validate_ontology_shacl",
    "bulk_load_ontology_facts",
    "check_ontology_quality_gate",
    "prove_ontology_goal",
    "explain_ontology_fact",
    "ontology_graph_neighbors",
    "ontology_graph_path",
    "ontology_graph_overview",
    "ontology_graph_communities",
    "ontology_query_stats",
)


def _defs(relPath: str) -> set:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def testHandlersLiveInReasoningModuleOnly():
    reasoningDefs = _defs(REASONING)
    mainDefs = _defs(MAIN)
    for name in HANDLERS:
        assert name in reasoningDefs, f"{name} 未落在 reasoning 模块"
        assert name not in mainDefs, f"{name} 在主模块仍有第二份定义"


def testReasoningRouteRegisteredOnMainRouter():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_reasoning as reasoning

    assert any(getattr(route, "original_router", None) is reasoning.router
               for route in main.router.routes), "主 router 未 include reasoning 子路由"


def testNoBackwardImportIntoMain():
    tree = ast.parse((ROOT / REASONING).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "neurova.api.endpoints.knowledge_ontology":
            raise AssertionError("reasoning 反向 import 主模块会成环")
        if isinstance(node, ast.Import) and any(
                a.name == "neurova.api.endpoints.knowledge_ontology" for a in node.names):
            raise AssertionError("reasoning 反向 import 主模块会成环")
