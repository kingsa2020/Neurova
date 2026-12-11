# -*- coding: utf-8 -*-
"""EvolutionPolicy 运行时读取面（P3-2 后续：策略版本 → 执行参数）。

策略台账是版本化事实源；本模块只负责把**最新入账版本**翻译成运行时执行参数，
不做缓存、不另存第二份策略：

- canaryWindow：观测窗覆盖（None=治理设置）；
- shadowConcurrency：影子验证并发度；
- maxWallMs / maxTokensPerGeneration：单代预算；
- sourceWeights：跨臂候选调度权重（``GenerationOrchestrator.
  weightedPendingCandidates`` 消费：rsi/eval/external 三臂的调度顺序与配额）。

账本读取失败按 fail-soft 回落到"无策略覆盖"——治理默认值仍然生效，但必须
留 warning，不静默假装有策略。
"""

from __future__ import annotations

from typing import Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "activeEvolutionPolicy",
    "activeCanaryWindow",
    "activeShadowConcurrency",
    "activeGenerationBudget",
    "activeSourceWeights",
    "budgetViolation",
]


def activeEvolutionPolicy():
    """最新入账的 EvolutionPolicy；无版本/读取失败返回 None（用治理默认）。"""
    from neurova.evolution.rsi.policy import EvolutionPolicy, get_shared_policy_ledger

    try:
        latest = get_shared_policy_ledger().latest()
        if latest is None:
            return None
        return EvolutionPolicy.fromDict(latest["policy"])
    except Exception as exc:  # noqa: BLE001 - 台账故障按无策略覆盖运行
        logger.warning("策略台账读取失败，按治理默认值运行: %s", exc)
        return None


def activeCanaryWindow() -> Optional[int]:
    policy = activeEvolutionPolicy()
    return None if policy is None else policy.canaryWindow


def activeShadowConcurrency() -> int:
    policy = activeEvolutionPolicy()
    return 1 if policy is None else int(policy.shadowConcurrency)


def activeGenerationBudget() -> Optional[Tuple[int, int]]:
    """(maxTokensPerGeneration, maxWallMs)；无策略版本返回 None。"""
    policy = activeEvolutionPolicy()
    if policy is None:
        return None
    return int(policy.maxTokensPerGeneration), int(policy.maxWallMs)


def activeSourceWeights() -> Optional[dict]:
    """来源权重（多源候选调度消费；无策略版本返回 None=按现存源均分）。"""
    policy = activeEvolutionPolicy()
    return None if policy is None else dict(policy.sourceWeights)


def budgetViolation(
    budget: Optional[Tuple[int, int]], *, elapsedMs: float, tokenDelta: int
) -> str:
    """单代预算判据：超限返回可读原因，未超/无策略返回空串（纯函数，可测）。"""
    if budget is None:
        return ""
    maxTokens, maxWallMs = int(budget[0]), int(budget[1])
    if float(elapsedMs) > maxWallMs:
        return f"世代墙钟 {float(elapsedMs):.0f}ms 超出策略预算 {maxWallMs}ms"
    if int(tokenDelta) > maxTokens:
        return f"世代 token {int(tokenDelta)} 超出策略预算 {maxTokens}"
    return ""
