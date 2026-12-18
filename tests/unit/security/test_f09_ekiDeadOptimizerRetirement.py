# -*- coding: utf-8 -*-
"""F-09：EKI 死优化器与 GP 代理退役后不得复活，Cholesky 留在 inversion。"""
from __future__ import annotations

import importlib
import importlib.util


def testDeadOptimizerAndGpSurrogateModulesAreRetired():
    for moduleName in (
        "neurova.cognitive_layers.memory_layer.bayesian_eki.cognitive_optimizer",
        "neurova.cognitive_layers.memory_layer.bayesian_eki.gp_surrogate",
    ):
        assert importlib.util.find_spec(moduleName) is None, (
            f"{moduleName} 无生产消费者，必须按 R8 退役"
        )


def testBayesianEkiPackageOnlyExportsLiveEkiUpdate():
    package = importlib.import_module(
        "neurova.cognitive_layers.memory_layer.bayesian_eki"
    )
    for retired in (
        "GaussianProcessSurrogate",
        "EKICognitiveOptimizer",
        "get_cognitive_optimizer",
        "reset_cognitive_optimizer",
        "TaskValue",
        "TaskResult",
        "MemoryState",
        "ReinforcementAction",
    ):
        assert not hasattr(package, retired), f"已退役入口 {retired} 不得回流"
    assert callable(package.ekiUpdate)
    assert "ekiUpdate" in (package.__all__ or [])


def testJitteredCholeskyLivesInInversionWithoutScipyImport():
    inversion = importlib.import_module(
        "neurova.cognitive_layers.memory_layer.bayesian_eki.inversion"
    )
    assert callable(getattr(inversion, "_jitteredCholesky", None)), (
        "inversion.ekiUpdate 依赖的 _jitteredCholesky 应收口在 inversion 自身"
    )
    source = open(inversion.__file__, "r", encoding="utf-8").read()
    assert "gp_surrogate" not in source
    assert "scipy" not in source
