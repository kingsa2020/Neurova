# -*- coding: utf-8 -*-
"""knowledge_ontology S2 写面 + B8 候选段迁出契约（T6 第八刀）。

- 术语/规则 CRUD、影响面、未知关系候选审核只在 `knowledge_ontology_write` 定义；
- 请求模型与四个写面 helper 随段迁出；
- 主模块只 include 子路由，不再有同定义；write 不反向 import 主模块。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = "neurova/api/endpoints/knowledge_ontology.py"
WRITE = "neurova/api/endpoints/knowledge_ontology_write.py"

MOVED = (
    "TermWriteRequest",
    "RuleWriteRequest",
    "_registerTerm",
    "_putDeclaration",
    "_fullImpact",
    "_impactBlocksDelete",
    "create_ontology_term",
    "update_ontology_term",
    "delete_ontology_term",
    "get_derivation_chain",
    "list_relation_candidates",
    "approve_relation_candidate",
    "reject_relation_candidate",
    "create_ontology_rule",
    "update_ontology_rule",
    "delete_ontology_rule",
    "get_ontology_impact",
)


def _names(relPath: str) -> set:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def testWriteFaceLiveInWriteModuleOnly():
    writeDefs = _names(WRITE)
    mainDefs = _names(MAIN)
    for name in MOVED:
        assert name in writeDefs, f"{name} 未落在 write 模块"
        assert name not in mainDefs, f"{name} 在主模块仍有第二份定义"


def testWriteRouteRegisteredOnMainRouter():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_write as write

    assert any(getattr(route, "original_router", None) is write.router
               for route in main.router.routes), "主 router 未 include write 子路由"


def testNoBackwardImportIntoMain():
    tree = ast.parse((ROOT / WRITE).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "neurova.api.endpoints.knowledge_ontology":
            raise AssertionError("write 反向 import 主模块会成环")
        if isinstance(node, ast.Import) and any(
                a.name == "neurova.api.endpoints.knowledge_ontology" for a in node.names):
            raise AssertionError("write 反向 import 主模块会成环")
