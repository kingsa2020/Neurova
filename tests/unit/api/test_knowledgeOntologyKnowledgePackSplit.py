# -*- coding: utf-8 -*-
"""knowledge_ontology 知识包段迁出契约（T6 第三刀）。

- 四个知识包端点与三个 pack 专属 helper 只在 `knowledge_ontology_knowledge_pack` 定义；
- 共享 helper（租户/管理员门/三件套装配）收口到 `knowledge_ontology_common`，主模块再导出同一对象；
- pack 子路由由主模块 `include_router` 注册（路径仍在主 router 上）；
- pack/common 都不反向 import 主模块（无环）。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = "neurova/api/endpoints/knowledge_ontology.py"
PACK = "neurova/api/endpoints/knowledge_ontology_knowledge_pack.py"
COMMON = "neurova/api/endpoints/knowledge_ontology_common.py"

HANDLERS = (
    "validate_knowledge_pack",
    "export_knowledge_pack",
    "import_knowledge_pack",
    "verify_knowledge_pack",
)


def _defs(relPath: str) -> set:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _importsMain(relPath: str) -> bool:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "neurova.api.endpoints.knowledge_ontology":
            return True
        if isinstance(node, ast.Import) and any(
                a.name == "neurova.api.endpoints.knowledge_ontology" for a in node.names):
            return True
    return False


def testHandlersLiveInPackModuleOnly():
    packDefs = _defs(PACK)
    mainDefs = _defs(MAIN)
    for name in HANDLERS:
        assert name in packDefs, f"{name} 未落在 knowledge_pack 模块"
        assert name not in mainDefs, f"{name} 在主模块仍有第二份定义"


def testPackHelpersLiveInPackModuleOnly():
    packDefs = _defs(PACK)
    mainDefs = _defs(MAIN)
    for name in ("_requireKnowledgePack", "_dropKnowledgePackScope", "_auditPackImport"):
        assert name in packDefs, f"{name} 未随 pack 段迁出"
        assert name not in mainDefs, f"{name} 在主模块仍有第二份定义"


def testSharedHelpersSingleSourceAndReExported():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_common as common

    mainDefs = _defs(MAIN)
    for name in ("_tenantOf", "_requireAdmin", "_ontologyParts"):
        assert name not in mainDefs, f"{name} 在主模块仍有定义（应为 common 单源 + 再导出）"
        assert getattr(main, name) is getattr(common, name), f"{name} 再导出不是同一对象"


def testRequireKnowledgePackReExportedFromMain():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_knowledge_pack as pack

    assert main._requireKnowledgePack is pack._requireKnowledgePack


def testPackRoutesRegisteredOnMainRouter():
    """FastAPI 的 include_router 以 `_IncludedRouter` 包装子路由（不展开成 path），
    故按包装对象的 `original_router` 判同一性，不按扁平 path 列表判。"""
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_knowledge_pack as pack

    assert any(getattr(route, "original_router", None) is pack.router
               for route in main.router.routes), "主 router 未 include pack 子路由"


def testNoBackwardImportIntoMain():
    assert not _importsMain(PACK), "knowledge_pack 反向 import 主模块会成环"
    assert not _importsMain(COMMON), "common 反向 import 主模块会成环"
