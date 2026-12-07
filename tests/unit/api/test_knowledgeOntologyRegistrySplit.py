# -*- coding: utf-8 -*-
"""knowledge_ontology 领域包/动作/函数/状态机/webhook 段迁出契约（T6 第七刀）。

- 十八个端点只在 `knowledge_ontology_registry` 定义；
- 主模块只 include 子路由，不再有同定义；
- registry 不反向 import 主模块（无环）。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = "neurova/api/endpoints/knowledge_ontology.py"
REGISTRY = "neurova/api/endpoints/knowledge_ontology_registry.py"

HANDLERS = (
    "get_domain_pack_attribution",
    "verify_domain_pack_integrity",
    "list_domain_packs",
    "import_domain_pack",
    "list_ontology_actions",
    "create_ontology_action",
    "delete_ontology_action",
    "list_ontology_functions",
    "create_ontology_function",
    "compute_ontology_function",
    "delete_ontology_function",
    "list_state_machines",
    "create_state_machine",
    "get_webhook_config",
    "rotate_webhook_secret",
    "simulate_webhook_push",
    "receive_webhook_push",
    "get_webhook_dedup_stats",
)


def _defs(relPath: str) -> set:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def testHandlersLiveInRegistryModuleOnly():
    registryDefs = _defs(REGISTRY)
    mainDefs = _defs(MAIN)
    for name in HANDLERS:
        assert name in registryDefs, f"{name} 未落在 registry 模块"
        assert name not in mainDefs, f"{name} 在主模块仍有第二份定义"


def testRegistryRouteRegisteredOnMainRouter():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_registry as registry

    assert any(getattr(route, "original_router", None) is registry.router
               for route in main.router.routes), "主 router 未 include registry 子路由"


def testNoBackwardImportIntoMain():
    tree = ast.parse((ROOT / REGISTRY).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "neurova.api.endpoints.knowledge_ontology":
            raise AssertionError("registry 反向 import 主模块会成环")
        if isinstance(node, ast.Import) and any(
                a.name == "neurova.api.endpoints.knowledge_ontology" for a in node.names):
            raise AssertionError("registry 反向 import 主模块会成环")
