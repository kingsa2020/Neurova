"""
EKI 单步更新（Ensemble Kalman Inversion）

现役组件:
- ekiUpdate —— 一步随机集合卡尔曼反演更新（扰动观测 + 协方差膨胀）；
  EKIModule 的记忆状态更新复用本函数（单一事实源）

已退役（无生产消费者，R8）:
- 完整批量求解器 EnsembleKalmanInversion
- EKICognitiveOptimizer / TaskValue / TaskResult / MemoryState / ReinforcementAction
- GaussianProcessSurrogate 与 gp_surrogate 模块（Cholesky 已收口在 inversion.py）
"""

from .inversion import ekiUpdate

__all__ = ["ekiUpdate"]
