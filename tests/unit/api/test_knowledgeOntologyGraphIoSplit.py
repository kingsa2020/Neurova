# -*- coding: utf-8 -*-
"""knowledge_ontology 图导出/工件/导入/社区段迁出契约（T6 第四刀）。

- 十五个端点只在 `knowledge_ontology_graph_io` 定义；
- 主模块不再有同定义（只 include 子路由）；
- 子路由由主模块注册（`_IncludedRouter.original_router` 判同一性）；
- graph_io 不反向 import 主模块（无环）。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = "neurova/api/endpoints/knowledge_ontology.py"
GRAPH_IO = "neurova/api/endpoints/knowledge_ontology_graph_io.py"

HANDLERS = (
    "export_ontology_graphml",
    "export_ontology_gexf",
    "export_ontology_cypher",
    "export_ontology_csv",
    "run_ontology_sparql",
    "list_ontology_artifacts",
    "get_ontology_artifact_content",
    "verify_ontology_artifact",
    "get_latest_import_artifact",
    "import_ontology_rdf",
    "run_ontology_abduce",
    "search_ontology_community",
    "detect_ontology_communities",
    "refresh_ontology_communities",
    "list_ontology_communities",
)


def _defs(relPath: str) -> set:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def testHandlersLiveInGraphIoModuleOnly():
    graphDefs = _defs(GRAPH_IO)
    mainDefs = _defs(MAIN)
    for name in HANDLERS:
        assert name in graphDefs, f"{name} 未落在 graph_io 模块"
        assert name not in mainDefs, f"{name} 在主模块仍有第二份定义"


def testGraphIoRouteRegisteredOnMainRouter():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_graph_io as graphIo

    assert any(getattr(route, "original_router", None) is graphIo.router
               for route in main.router.routes), "主 router 未 include graph_io 子路由"


def testNoBackwardImportIntoMain():
    tree = ast.parse((ROOT / GRAPH_IO).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "neurova.api.endpoints.knowledge_ontology":
            raise AssertionError("graph_io 反向 import 主模块会成环")
        if isinstance(node, ast.Import) and any(
                a.name == "neurova.api.endpoints.knowledge_ontology" for a in node.names):
            raise AssertionError("graph_io 反向 import 主模块会成环")
