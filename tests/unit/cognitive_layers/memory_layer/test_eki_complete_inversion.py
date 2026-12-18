"""EKI 单步更新验收测试。

覆盖 ekiUpdate 与 EKIModule 活链接线；无生产消费者的完整求解器、认知优化器与
高斯过程代理已按 R8 退役（见 test_dead_api_retirement / F-09 守卫）。
"""
from __future__ import annotations

import os
import sys

import numpy as np

# 确保能导入 neurova
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "..")))

from neurova.cognitive_layers.memory_layer.bayesian_eki import ekiUpdate
from neurova.cognitive_layers.memory_layer.modules.eki_module import EKIModule


# ────── 单步 EKI 更新 ──────


class TestEkiUpdateStep:
    @staticmethod
    def _linearResponse(theta: np.ndarray) -> np.ndarray:
        return np.stack([theta[:, 0] + theta[:, 1], theta[:, 0] - theta[:, 1]], axis=1)

    def test_eki_update_reduces_misfit(self):
        rng = np.random.default_rng(0)
        theta = rng.standard_normal((40, 2))
        g = self._linearResponse(theta)
        yObs = np.array([1.0, -0.5])
        gamma = 0.01 * np.eye(2)
        misfitBefore = float(np.mean(np.sum((g - yObs) ** 2 / np.diag(gamma), axis=1)))
        thetaNew = ekiUpdate(theta, g, yObs, gamma, np.random.default_rng(1))
        gNew = self._linearResponse(thetaNew)
        misfitAfter = float(np.mean(np.sum((gNew - yObs) ** 2 / np.diag(gamma), axis=1)))
        assert misfitAfter < misfitBefore

    def test_eki_update_keeps_ensemble_diverse(self):
        rng = np.random.default_rng(0)
        theta = rng.standard_normal((40, 3))
        g = theta[:, [0]]
        thetaNew = ekiUpdate(
            theta, g, np.array([0.7]), np.array([[0.05]]), np.random.default_rng(2)
        )
        assert float(np.std(thetaNew[:, 0])) > 0.0

    def test_eki_update_deterministic_mode_moves_mean(self):
        rng = np.random.default_rng(0)
        theta = rng.standard_normal((30, 1)) * 0.5
        g = theta.copy()
        thetaNew = ekiUpdate(
            theta, g, np.array([2.0]), np.array([[0.1]]), np.random.default_rng(3),
            stochastic=False,
        )
        assert abs(float(np.mean(thetaNew)) - 2.0) < abs(float(np.mean(theta)) - 2.0)


# ────── EKIModule 接线（活链：/eki/* → manager → EKIModule） ──────


class TestEkiModuleWiring:
    def test_observation_pulls_importance_toward_value(self):
        module = EKIModule(ensemble_size=12, seed=42)
        module.init()
        module.initialize_state(memory_id="m1", importance=0.2)
        first = module.predict_importance("m1")
        for _ in range(5):
            module.update_with_observation(memory_id="m1", observation=0.9)
        afterMany = module.predict_importance("m1")
        assert 0.0 <= first <= 1.0
        assert afterMany > first  # 观测 0.9 应把重要性往上拉
        assert afterMany < 1.0

    def test_different_observations_diverge(self):
        module = EKIModule(ensemble_size=12, seed=42)
        module.init()
        module.initialize_state(memory_id="high", importance=0.5)
        module.initialize_state(memory_id="low", importance=0.5)
        for _ in range(5):
            module.update_with_observation(memory_id="high", observation=0.95)
            module.update_with_observation(memory_id="low", observation=0.05)
        assert module.predict_importance("high") > module.predict_importance("low")

    def test_batch_update_contract_kept(self):
        module = EKIModule(ensemble_size=10)
        module.init()
        module.initialize_state(memory_id="a", importance=0.5)
        results = module.batch_update(updates=[("a", 0.8)])
        assert "a" in results
        assert 0.0 <= results["a"] <= 1.0
