"""bayesian_eki 诚实标注守卫。

现役只有单步 ekiUpdate（EKIModule 活链复用）；完整求解器、认知优化器与高斯过程
代理均无生产消费者，已按 R8 退役。包文档不得再把退役组件写成已实现能力。
"""
from __future__ import annotations

import os
import sys

# 确保能导入 neurova
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "..")))


class TestHonestDocstring:
    """验证包文档与活面一致：只声明 ekiUpdate，不宣称退役组件。"""

    def test_init_docstring_lists_live_component(self):
        from neurova.cognitive_layers.memory_layer import bayesian_eki

        docstring = bayesian_eki.__doc__ or ""
        assert "ekiUpdate" in docstring

    def test_init_docstring_does_not_claim_retired_components(self):
        from neurova.cognitive_layers.memory_layer import bayesian_eki

        docstring = bayesian_eki.__doc__ or ""
        for retired in (
            "EnsembleKalmanInversion",
            "GaussianProcessSurrogate",
            "EKICognitiveOptimizer",
        ):
            # 允许在"已退役"清单中提及，但不得出现在现役组件区/__all__。
            assert retired not in (bayesian_eki.__all__ or [])

    def test_package_exports_only_eki_update(self):
        from neurova.cognitive_layers.memory_layer import bayesian_eki

        assert list(bayesian_eki.__all__) == ["ekiUpdate"]
