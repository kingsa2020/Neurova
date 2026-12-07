# -*- coding: utf-8 -*-
"""knowledge_ontology B2 校验 + B6 流水线段迁出契约（T6 第五刀）。

- B2/B6 的模型与端点在 `knowledge_ontology_pipeline` 唯一定义；
- 主模块再导出 `OntologyValidateRequest`/`validateOntologyCandidates`（历史测试路径）；
- `_landActivity` 收口到 common（主模块与 pipeline 共用）；
- pipeline 子路由由主模块 include，且不反向 import 主模块。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MAIN = "neurova/api/endpoints/knowledge_ontology.py"
PIPELINE = "neurova/api/endpoints/knowledge_ontology_pipeline.py"
COMMON = "neurova/api/endpoints/knowledge_ontology_common.py"

MOVED = (
    "OntologyValidateCandidate",
    "OntologyValidateRequest",
    "validateOntologyCandidates",
    "PipelineTermUpsert",
    "PipelineRuleRegistration",
    "PipelineFactCandidate",
    "PipelineRunRequest",
    "runOntologyPipeline",
    "getOntologyPipelineDiff",
    "PipelineRollbackRequest",
    "rollbackOntologyPipeline",
)


def _names(relPath: str) -> set:
    tree = ast.parse((ROOT / relPath).read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def testB2B6LiveInPipelineModuleOnly():
    pipelineDefs = _names(PIPELINE)
    mainDefs = _names(MAIN)
    for name in MOVED:
        assert name in pipelineDefs, f"{name} 未落在 pipeline 模块"
        assert name not in mainDefs, f"{name} 在主模块仍有第二份定义"


def testValidateNamesReExportedFromMain():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_pipeline as pipeline

    assert main.OntologyValidateRequest is pipeline.OntologyValidateRequest
    assert main.validateOntologyCandidates is pipeline.validateOntologyCandidates


def testLandActivitySingleSource():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_common as common

    assert "_landActivity" not in _names(MAIN), "主模块不应再有 _landActivity 定义"
    assert "_landActivity" in _names(COMMON), "_landActivity 应落在 common"
    assert main._landActivity is common._landActivity


def testPipelineRouteRegisteredOnMainRouter():
    from neurova.api.endpoints import knowledge_ontology as main
    from neurova.api.endpoints import knowledge_ontology_pipeline as pipeline

    assert any(getattr(route, "original_router", None) is pipeline.router
               for route in main.router.routes), "主 router 未 include pipeline 子路由"


def testNoBackwardImportIntoMain():
    tree = ast.parse((ROOT / PIPELINE).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "neurova.api.endpoints.knowledge_ontology":
            raise AssertionError("pipeline 反向 import 主模块会成环")
        if isinstance(node, ast.Import) and any(
                a.name == "neurova.api.endpoints.knowledge_ontology" for a in node.names):
            raise AssertionError("pipeline 反向 import 主模块会成环")
