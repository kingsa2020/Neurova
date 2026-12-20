# -*- coding: utf-8 -*-
"""敏感写入作用域策略配置面（HS-20）——按四元作用域读写/校验/审计的单点。

配置形状（``sensitivePolicy``）::

    {
      "writeAction": "redact" | "log_only" | "mask" | "encrypt",  # 本作用域写入处置覆写
      "excludedTags": ["low-risk-pii", ...]                       # 本作用域排除的规则标签
    }

存储走既有治理设置通道（``governance_settings.json`` 的 ``sensitive_policies`` 键，
按四元作用域 canonical key 映射，与 ``consolidation_policies`` 同一作用域配置通道）。
缺省字段回退既有全局开关（``NEUROVA_MEMORY_SECURITY_WRITE_ACTION`` / 默认 ``redact``），
排除标签按 ``sensitive_info`` 单源规则表上的 ``tags`` 过滤；仅影响当前作用域，
不回溯修改其他作用域。写/清落仓内审计单源；非法配置抛 ``SensitivePolicyError``。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 治理设置里的存储键（与 governance_settings.DEFAULTS 同步登记）
STORAGE_KEY = "sensitive_policies"

POLICY_FIELDS = ("writeAction", "excludedTags")


class SensitivePolicyError(ValueError):
    """敏感写入作用域策略不合法（写面拒写并点名原因；API 映射 400）。"""


def _normalizedScope(scope: Iterable[Any]) -> Tuple[str, str, str, str]:
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


def _scopeKeyOf(scope: Iterable[Any]) -> str:
    from neurova.cognitive_layers.memory_layer.consolidation_policy import scopePolicyKey

    return scopePolicyKey(scope)


def _validWriteActions() -> Tuple[str, ...]:
    from neurova.cognitive_layers.memory_layer.security import VALID_STORAGE_ACTIONS

    return VALID_STORAGE_ACTIONS


def validateSensitivePolicy(policy: Any) -> Dict[str, Any]:
    """校验并归一策略（返回只含有效字段的新 dict；非法抛 SensitivePolicyError）。"""
    if policy is None:
        return {}
    if not isinstance(policy, dict):
        raise SensitivePolicyError(
            f"sensitivePolicy 必须为对象，实际 {type(policy).__name__}"
        )
    unknown = sorted(str(key) for key in policy if str(key) not in POLICY_FIELDS)
    if unknown:
        raise SensitivePolicyError(f"sensitivePolicy 含未知字段: {unknown}")
    out: Dict[str, Any] = {}
    if "writeAction" in policy and policy.get("writeAction") is not None:
        value = policy.get("writeAction")
        if not isinstance(value, str):
            raise SensitivePolicyError("writeAction 必须为字符串")
        action = value.strip().lower()
        valid = _validWriteActions()
        if action not in valid:
            raise SensitivePolicyError(
                f"writeAction 非法：{value!r}，可选值 {list(valid)}"
            )
        out["writeAction"] = action
    if "excludedTags" in policy and policy.get("excludedTags") is not None:
        rawTags = policy.get("excludedTags")
        if isinstance(rawTags, str) or not isinstance(rawTags, (list, tuple)):
            raise SensitivePolicyError("excludedTags 必须为字符串数组")
        from neurova.security.sensitive_info import allRuleTags

        allowed = set(allRuleTags())
        normalized: list = []
        for tag in rawTags:
            if not isinstance(tag, str) or not tag.strip():
                raise SensitivePolicyError(f"excludedTags 含非法标签: {tag!r}")
            key = tag.strip()
            if key not in allowed:
                raise SensitivePolicyError(
                    f"excludedTags 含未知标签: {key!r}，可选值 {sorted(allowed)}"
                )
            if key not in normalized:
                normalized.append(key)
        if normalized:
            out["excludedTags"] = sorted(normalized)
    return out


def _rawOverrides() -> Dict[str, Any]:
    from neurova.security.governance_settings import load_governance_settings

    raw = load_governance_settings().get(STORAGE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


def _validOverrides() -> Dict[str, Dict[str, Any]]:
    """读面归一：非法存量条目忽略并留告警（fail-soft 回退默认，不炸写入）。"""
    out: Dict[str, Dict[str, Any]] = {}
    for key, value in _rawOverrides().items():
        try:
            normalized = validateSensitivePolicy(value)
        except SensitivePolicyError as e:
            logger.warning("敏感策略存量条目非法（忽略）key=%s: %s", key, e)
            continue
        if normalized:
            out[str(key)] = normalized
    return out


def _storedFor(scope: Optional[Iterable[Any]]) -> Dict[str, Any]:
    if scope is None:
        return {}
    return dict(_validOverrides().get(_scopeKeyOf(scope)) or {})


def _globalWriteAction() -> str:
    from neurova.cognitive_layers.memory_layer.security import memory_write_action

    return memory_write_action()


def resolveSensitiveWriteAction(
    scope: Optional[Iterable[Any]] = None, *, fallback: Optional[str] = None,
) -> str:
    """解析当前作用域实际写入处置：作用域覆写 > 调用方回退 > 全局默认/环境开关。"""
    if scope is not None:
        action = _storedFor(scope).get("writeAction")
        if action:
            return str(action)
    if fallback is not None:
        return str(fallback)
    return _globalWriteAction()


def effectiveSensitivePolicy(scope: Optional[Iterable[Any]] = None) -> Dict[str, Any]:
    """按作用域解析实际生效策略（缺省字段回退全局开关）。"""
    stored = _storedFor(scope)
    overrideAction = stored.get("writeAction")
    action = overrideAction or _globalWriteAction()
    return {
        "writeAction": action,
        "writeActionSource": "override" if overrideAction else "global",
        "excludedTags": list(stored.get("excludedTags") or []),
        "overridden": bool(stored),
    }


def excludedRuleNamesForScope(scope: Optional[Iterable[Any]] = None) -> frozenset:
    """当前作用域被排除标签覆盖的规则名集合（标签来自规则表单源 tags）。"""
    if scope is None:
        return frozenset()
    tags = set(_storedFor(scope).get("excludedTags") or [])
    if not tags:
        return frozenset()
    from neurova.security.sensitive_info import SENSITIVE_RULES

    return frozenset(
        rule.name for rule in SENSITIVE_RULES if tags & set(rule.tags)
    )


def rulesForScope(
    scope: Optional[Iterable[Any]] = None, *, base: Optional[Iterable[Any]] = None,
) -> Tuple[Any, ...]:
    """按作用域返回启用规则投影（保持表序；未配置排除时返回原集合）。"""
    from neurova.security.sensitive_info import SENSITIVE_RULES

    source = tuple(base) if base is not None else SENSITIVE_RULES
    excluded = excludedRuleNamesForScope(scope)
    if not excluded:
        return source
    return tuple(rule for rule in source if rule.name not in excluded)


def getSensitivePolicy(scope: Iterable[Any]) -> Dict[str, Any]:
    """读面完整视图：作用域 + 生效值 + 覆写 + 默认值 + 可用标签单源。"""
    from neurova.security.sensitive_info import allRuleTags

    normalized = _normalizedScope(scope)
    key = _scopeKeyOf(normalized)
    stored = _validOverrides().get(key) or {}
    return {
        "scope": list(normalized),
        "scope_key": key,
        "policy": effectiveSensitivePolicy(normalized),
        "override": dict(stored),
        "defaults": {"writeAction": None, "excludedTags": []},
        "availableTags": list(allRuleTags()),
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
            logger.error("敏感策略审计未落库（action=%s）——须人工复核", action)
    except Exception as exc:  # noqa: BLE001 - 审计异常不影响策略保存
        logger.error("敏感策略审计异常（action=%s）：%s", action, exc)


def _persistPolicies(policies: Dict[str, Any]) -> bool:
    from neurova.security.governance_settings import save_governance_settings

    return bool(save_governance_settings({STORAGE_KEY: policies}))


def setSensitivePolicy(
    scope: Iterable[Any], policy: Any, *, actor: str = "",
) -> Dict[str, Any]:
    """写入/替换作用域策略（空策略=清空覆写回退全局）；返回生效值。"""
    normalizedScope = _normalizedScope(scope)
    key = _scopeKeyOf(normalizedScope)
    normalized = validateSensitivePolicy(policy)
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
            raise SensitivePolicyError("敏感策略持久化失败")
    action = "sensitive_policy_set" if normalized else "sensitive_policy_clear"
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
    return effectiveSensitivePolicy(normalizedScope)


def clearSensitivePolicy(scope: Iterable[Any], *, actor: str = "") -> Dict[str, Any]:
    """清空作用域策略覆写（回退全局开关/默认）；幂等。"""
    normalizedScope = _normalizedScope(scope)
    key = _scopeKeyOf(normalizedScope)
    from neurova.security import governance_settings as gs

    before: Dict[str, Any] = {}
    with gs._LOCK:
        raw = gs.load_governance_settings().get(STORAGE_KEY)
        policies = dict(raw) if isinstance(raw, dict) else {}
        if isinstance(policies.get(key), dict):
            before = dict(policies[key])
        policies.pop(key, None)
        if not _persistPolicies(policies):
            raise SensitivePolicyError("敏感策略持久化失败")
    _auditPolicyEvent(
        "sensitive_policy_clear",
        actor=actor,
        scope=normalizedScope,
        details={
            "scope": list(normalizedScope),
            "scope_key": key,
            "before": before,
            "policy": {},
        },
    )
    return effectiveSensitivePolicy(normalizedScope)