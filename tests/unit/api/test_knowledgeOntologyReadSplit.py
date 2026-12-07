# -*- coding: utf-8 -*-
"""knowledge_ontology 读面段迁出契约（T6 第九刀）。

- schema 投影三 helper 与读面九端点只在 `knowledge_ontology_read` 定义；
- 主模块再导出 `ontologySchemaData`（knowledge_graph_api 与测试的既有导入路径）；
- read 子路由由主模块 include，且不反向 import 主模块。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = "neurova/api/endpoints/knowledge_ontology.py"
READ = "neurova/api/endpoints/knowledge_ontology_read.py"

MOVED = (
    "_schemaVersion",
    "ontologySchemaData",
    "_termsView",
    "list_ontology_events",
    "list_ontology_terms",
    "get_ontology_schema",
    "getOntologyQualityReport",
    "export_ontology_turtle",
    "export_ontology_jsonld",
    "export_ontology_owl",
    "export_ontology_shacl",
    "export_ontology_prov",
)


def _names(relPath: str) -> set:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def testReadFaceLiveInReadModuleOnly():
    readDefs = _names(READ)
    mainDefs = _names(MAIN)
    for name in MOVED:
        assert name in readDefs, f"{name} 未落在 read 模块"
        assert name not in mainDefs, f"{name} 在主模块仍有第二份定义"


def testSchemaDataReExportedFromMain():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_read as read

    assert main.ontologySchemaData is read.ontologySchemaData


def testReadRouteRegisteredOnMainRouter():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_read as read

    assert any(getattr(route, "original_router", None) is read.router
               for route in main.router.routes), "主 router 未 include read 子路由"


def testNoBackwardImportIntoMain():
    tree = ast.parse((ROOT / READ).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "neurova.api.endpoints.knowledge_ontology":
            raise AssertionError("read 反向 import 主模块会成环")
        if isinstance(node, ast.Import) and any(
                a.name == "neurova.api.endpoints.knowledge_ontology" for a in node.names):
            raise AssertionError("read 反向 import 主模块会成环")
