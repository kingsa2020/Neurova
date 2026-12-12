# -*- coding: utf-8 -*-
"""P6-1 L3 自演化对象注册面（只读索引，变更仍走 EvolutionPolicy 版本账）。

L3 对象（改进器策略参数）不允许就地改写：可演化字段、允许区间、缺省值
全部来自 ``policy.py`` 的 forbidden 常量；本模块只把它们登记成可读清单，
并给出当前生效值/未配置状态。真正的变更入口仍是人工批准或 phase≥4 自动
入账的 EvolutionPolicy 版本，越界在构造期被拒。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from neurova.evolution.rsi import policy as policyModule

__all__ = ["L3_OBJECTS", "l3RegistryReadout"]

#: L3 自演化对象清单（id → policy 字段 + 区间来源）；区间常量不在本模块复制。
L3_OBJECTS = (
    {
        "objectId": "l3.policy.sourceWeights",
        "field": "sourceWeights",
        "kind": "weights",
        "bounds": (0.0, 1.0),
        "mutation": "evolutionPolicy",
    },
    {
        "objectId": "l3.policy.maxTokensPerGeneration",
        "field": "maxTokensPerGeneration",
        "kind": "int",
        "bounds": (
            policyModule.MIN_MAX_TOKENS_PER_GENERATION,
            policyModule.MAX_MAX_TOKENS_PER_GENERATION,
        ),
        "mutation": "evolutionPolicy",
    },
    {
        "objectId": "l3.policy.maxWallMs",
        "field": "maxWallMs",
        "kind": "int",
        "bounds": (policyModule.MIN_MAX_WALL_MS, policyModule.MAX_MAX_WALL_MS),
        "mutation": "evolutionPolicy",
    },
    {
        "objectId": "l3.policy.shadowConcurrency",
        "field": "shadowConcurrency",
        "kind": "int",
        "bounds": (
            policyModule.MIN_SHADOW_CONCURRENCY,
            policyModule.MAX_SHADOW_CONCURRENCY,
        ),
        "mutation": "evolutionPolicy",
    },
    {
        "objectId": "l3.policy.canaryWindow",
        "field": "canaryWindow",
        "kind": "int?",
        "bounds": (
            policyModule.MIN_CANARY_WINDOW_SECONDS,
            policyModule.MAX_CANARY_WINDOW_SECONDS,
        ),
        "mutation": "evolutionPolicy",
        "nullable": True,
    },
)


def l3RegistryReadout(policy: Optional[Any] = None) -> Dict[str, Any]:
    """L3 对象清单 + 当前策略值（无策略版本时 value=None/state=default）。"""
    payload = policy.toDict() if policy is not None else {}
    entries = []
    for spec in L3_OBJECTS:
        entry = {
            "objectId": spec["objectId"],
            "kind": spec["kind"],
            "bounds": list(spec["bounds"]),
            "mutation": spec["mutation"],
            "nullable": bool(spec.get("nullable")),
        }
        if policy is None:
            entry["state"] = "default"
            entry["value"] = None
        else:
            entry["state"] = "configured"
            entry["value"] = payload.get(spec["field"])
        entries.append(entry)
    return {
        "count": len(entries),
        "objects": entries,
        "note": "只读索引；变更入口=EvolutionPolicy 版本账（越界构造期拒绝）",
    }
