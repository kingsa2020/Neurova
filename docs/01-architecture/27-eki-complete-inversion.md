# 27. EKI 单步更新

> 状态：✅ 现役（2026-12-19 收口）
> 关键代码：`neurova/cognitive_layers/memory_layer/bayesian_eki/inversion.py` + `modules/eki_module.py`
> 关联：[02-memory-system](02-memory-system.md)、[12-memory-temperature-mechanism](12-memory-temperature-mechanism.md)

## 1. 当前边界

`bayesian_eki` 当前只交付单步更新：

- `ekiUpdate`：一步随机集合卡尔曼更新，扰动观测并做协方差膨胀。
- `_jitteredCholesky`：病态/半正定协方差矩阵的抖动 Cholesky，已收口在 `inversion.py`。

无生产消费者的实现已按 R8 退役：完整求解器 `EnsembleKalmanInversion`（DEAD-10）、
`EKICognitiveOptimizer` 具名优化编排、`GaussianProcessSurrogate` 与 `gp_surrogate.py`
模块（`__init__.py` 仅导出 `ekiUpdate`）。`inversion.py` 不再加载 scipy/GP 模块。

## 2. 单步更新

逆问题设定：

```
y = G(θ) + η,   η ~ N(0, Γ),   先验 θ ~ N(m0, C0)
```

集合 `{θ_j}_{j=1..J}` 上的一步随机 EKI 更新：

```
C_θg = 1/(J-1) Σ (θ_j-θ̄)(g_j-ḡ)ᵀ
C_gg  = 1/(J-1) Σ (g_j-ḡ)(g_j-ḡ)ᵀ
y_j   = y + Γ^{1/2} ξ_j
θ_j   ← θ_j + Δt · C_θg (C_gg + Γ_eff)^{-1} (y_j - g_j)
```

`inflation=β` 对状态/响应异常值同乘 `√β` 后再估协方差；病态协方差通过 Cholesky 抖动兜底。

## 3. 仓内接线

```
/api/v1/memory/eki/* 端点
        │
        ▼
MemoryManager.eki_*
        │
        ▼
EKIModule.update_with_observation ──调用──> ekiUpdate
```

## 4. 使用示例

```python
from neurova.cognitive_layers.memory_layer.bayesian_eki import ekiUpdate

updated = ekiUpdate(
    ensemble=ensemble,
    responses=responses,
    observation=observation,
    gamma=gamma,
    stepSize=0.1,
    inflation=1.02,
)
```

## 5. 验证与边界

- 现役回归：`tests/unit/cognitive_layers/memory_layer/test_eki_complete_inversion.py`、
  `test_bayesian_eki_honest_docs.py`；
- 退役判据：`tests/unit/ci/test_dead_api_retirement.py` 禁止完整求解器重新进入包导出；
  `tests/unit/security/test_f09_ekiDeadOptimizerRetirement.py` 禁止优化器/GP 模块与包导出回流；
- 本模块只提供单步更新能力，不宣称完整反演管线或多输出代理能力已接线。
