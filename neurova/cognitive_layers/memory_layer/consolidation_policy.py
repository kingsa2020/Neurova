# -*- coding: utf-8 -*-
"""巩固策略配置面（HS-08）——按四元作用域读取/写入/校验/审计的单点。

配置形状（``consolidationPolicy``）::

    {
      "mission": str | None,          # 仅注入本作用域归纳提示词
      "maxSchemasPerCycle": int,      # 每周期每作用域 schema 上限（1..64）
      "maxCandidates": int,           # 每作用域选材上限（1..2000）
      "tokenBudget": int | None       # 每周期每作用域归纳提示词 token 预算（1..200000）
    }

存储走既有治理设置通道（``governance_settings.json`` 的 ``consolidation_policies``
键，按四元作用域 canonical key 映射）。缺省字段/清空覆写即回退 ``sleep_induction``
的既有具名常量（现读，不在此复制第二份默认值）。写入校验失败抛
``ConsolidationPolicyError``（API 层映射 400），写/清落仓内审计单源。
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 治理设置里的存储键（与 governance_settings.DEFAULTS 同步登记）
STORAGE_KEY = "consolidation_policies"

POLICY_FIELDS = ("mission", "maxSchemasPerCycle", "maxCandidates", "tokenBudget")

MISSION_MAX_CHARS = 500
MAX_SCHEMAS_BOUNDS = (1, 64)
MAX_CANDIDATES_BOUNDS = (1, 2000)
TOKEN_BUDGET_BOUNDS = (1, 200000)


class ConsolidationPolicyError(ValueError):
    """巩固策略不合法（写面拒写并点名原因；API 映射 400）。"""


def _normalizedScope(scope: Iterable[Any]) -> Tuple[str, str, str, str]:
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


def scopePolicyKey(scope: Iterable[Any]) -> str:
    """四元作用域 canonical key（JSON 数组串，稳定且可逆可读）。"""
    return json.dumps(list(_normalizedScope(scope)), ensure_ascii=False, separators=(",", ":"))


def validateConsolidationPolicy(policy: Any) -> Dict[str, Any]:
    """校验并归一策略（返回只含有效字段的新 dict；非法抛 ConsolidationPolicyError）。"""
    if policy is None:
        return {}
    if not isinstance(policy, dict):
        raise ConsolidationPolicyError(
            f"consolidationPolicy 必须为对象，实际 {type(policy).__name__}"
        )
    unknown = sorted(str(key) for key in policy if str(key) not in POLICY_FIELDS)
    if unknown:
        raise ConsolidationPolicyError(f"consolidationPolicy 含未知字段: {unknown}")
    out: Dict[str, Any] = {}
    if "mission" in policy:
        mission = policy.get("mission")
        if mission is not None:
            if not isinstance(mission, str):
                raise ConsolidationPolicyError("mission 必须为字符串")
            text = mission.strip()
            if len(text) > MISSION_MAX_CHARS:
                raise ConsolidationPolicyError(
                    f"mission 长度不能超过 {MISSION_MAX_CHARS} 字符"
                )
            if text:
                out["mission"] = text
    for field, bounds in (
        ("maxSchemasPerCycle", MAX_SCHEMAS_BOUNDS),
        ("maxCandidates", MAX_CANDIDATES_BOUNDS),
        ("tokenBudget", TOKEN_BUDGET_BOUNDS),
    ):
        if field not in policy:
            continue
        value = policy.get(field)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConsolidationPolicyError(f"{field} 必须为整数")
        low, high = bounds
        if not (low <= value <= high):
            raise ConsolidationPolicyError(
                f"{field} 须在 {low}..{high} 范围内，实际 {value}"
            )
        out[field] = int(value)
    return out


def _defaultLimits() -> Dict[str, Any]:
    """默认限制现读 sleep_induction 具名常量（不复制第二份数字）。"""
    from neurova.cognitive_layers.memory_layer import sleep_induction as si

    return {
        "mission": None,
        "maxSchemasPerCycle": int(si.INDUCTION_MAX_SCHEMAS_PER_CYCLE),
        "maxCandidates": int(si.INDUCTION_MAX_CANDIDATES),
        "tokenBudget": None,
    }


def _rawOverrides() -> Dict[str, Any]:
    from neurova.security.governance_settings import load_governance_settings

    raw = load_governance_settings().get(STORAGE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


def _validOverrides() -> Dict[str, Dict[str, Any]]:
    """读面归一：非法存量条目忽略并留告警（fail-soft 回退默认，不炸归纳）。"""
    out: Dict[str, Dict[str, Any]] = {}
    for key, value in _rawOverrides().items():
        try:
            normalized = validateConsolidationPolicy(value)
        except ConsolidationPolicyError as e:
            logger.warning("巩固策略存量条目非法（忽略）key=%s: %s", key, e)
            continue
        if normalized:
            out[str(key)] = normalized
    return out


def effectiveConsolidationPolicy(scope: Iterable[Any]) -> Dict[str, Any]:
    """按作用域解析实际生效策略（缺省字段回退既有具名常量）。"""
    key = scopePolicyKey(scope)
    stored = _validOverrides().get(key) or {}
    defaults = _defaultLimits()
    return {
        "mission": stored.get("mission"),
        "maxSchemasPerCycle": int(stored.get("maxSchemasPerCycle", defaults["maxSchemasPerCycle"])),
        "maxCandidates": int(stored.get("maxCandidates", defaults["maxCandidates"])),
        "tokenBudget": stored.get("tokenBudget", defaults["tokenBudget"]),
        "overridden": bool(stored),
    }


def consolidationPolicyStats(scope: Iterable[Any]) -> Dict[str, Any]:
    """stats 记录用摘要（实际生效值；不含 mission 原文）。"""
    effective = effectiveConsolidationPolicy(scope)
    return {
        "maxSchemasPerCycle": effective["maxSchemasPerCycle"],
        "maxCandidates": effective["maxCandidates"],
        "tokenBudget": effective["tokenBudget"],
        "missionSet": bool(effective.get("mission")),
        "source": "override" if effective.get("overridden") else "default",
    }


def getConsolidationPolicy(scope: Iterable[Any]) -> Dict[str, Any]:
    """读面完整视图：作用域 + 生效值 + 覆写 + 默认值。"""
    normalized = _normalizedScope(scope)
    key = scopePolicyKey(normalized)
    stored = _validOverrides().get(key) or {}
    defaults = _defaultLimits()
    return {
        "scope": list(normalized),
        "scope_key": key,
        "policy": effectiveConsolidationPolicy(normalized),
        "override": dict(stored),
        "defaults": defaults,
    }


def _auditPolicyEvent(action: str, *, actor: str, scope, details: Dict[str, Any]) -> None:
    """写/清审计（仓内审计单源；失败只留错误日志不阻断策略保存）。"""
    try:
        from neurova.security.audit_logger import (
            AuditEventType,
            AuditSeverity,
            log_audit,
        )

        ok = log_audit(
            AuditEventType.CONFIG_CHANGE,
            AuditSeverity.MEDIUM,
            user_id=str(actor or ""),
            action=action,
            details=details,
            resource_type="memory",
        )
        if not ok:
            logger.error("巩固策略审计未落库（action=%s）——须人工复核", action)
    except Exception as exc:  # noqa: BLE001 - 审计异常不影响策略保存
        logger.error("巩固策略审计异常（action=%s）：%s", action, exc)


def _persistPolicies(policies: Dict[str, Any]) -> bool:
    from neurova.security.governance_settings import save_governance_settings

    return bool(save_governance_settings({STORAGE_KEY: policies}))


def setConsolidationPolicy(
    scope: Iterable[Any], policy: Any, *, actor: str = "",
) -> Dict[str, Any]:
    """写入/替换作用域策略（空策略=清空覆写回退默认）；返回生效值。"""
    normalizedScope = _normalizedScope(scope)
    key = scopePolicyKey(normalizedScope)
    normalized = validateConsolidationPolicy(policy)
    from neurova.security import governance_settings as gs

    before: Dict[str, Any] = {}
    with gs._LOCK:
        raw = gs.load_governance_settings().get(STORAGE_KEY)
        policies = dict(raw) if isinstance(raw, dict) else {}
        before = dict(policies.get(key) or {}) if isinstance(policies.get(key), dict) else {}
        if normalized:
            policies[key] = normalized
        else:
            policies.pop(key, None)
        if not _persistPolicies(policies):
            raise ConsolidationPolicyError("巩固策略持久化失败")
    action = "consolidation_policy_set" if normalized else "consolidation_policy_clear"
    _auditPolicyEvent(
        action,
        actor=actor,
        scope=normalizedScope,
        details={
            "scope": list(normalizedScope),
            "scope_key": key,
            "before": before,
            "policy": normalized,
        },
    )
    return effectiveConsolidationPolicy(normalizedScope)


def clearConsolidationPolicy(scope: Iterable[Any], *, actor: str = "") -> Dict[str, Any]:
    """清空作用域策略覆写（回退具名常量默认）；幂等。"""
    normalizedScope = _normalizedScope(scope)
    key = scopePolicyKey(normalizedScope)
    from neurova.security import governance_settings as gs

    before: Dict[str, Any] = {}
    with gs._LOCK:
        raw = gs.load_governance_settings().get(STORAGE_KEY)
        policies = dict(raw) if isinstance(raw, dict) else {}
        if isinstance(policies.get(key), dict):
            before = dict(policies[key])
        policies.pop(key, None)
        if not _persistPolicies(policies):
            raise ConsolidationPolicyError("巩固策略持久化失败")
    _auditPolicyEvent(
        "consolidation_policy_clear",
        actor=actor,
        scope=normalizedScope,
        details={
            "scope": list(normalizedScope),
            "scope_key": key,
            "before": before,
            "policy": {},
        },
    )
    return effectiveConsolidationPolicy(normalizedScope)
