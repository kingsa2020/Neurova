# -*- coding: utf-8 -*-
"""身份与部门事实 → AccessPolicy 输入的适配层（specs/2026-12-31 §4.4，Batch 1）。

本模块只做取数与映射，不做裁决：
- `principalFromIdentity`：身份字典（JWT / APIKey / 服务令牌 / 默认匿名）→ `PrincipalFacts`；
  `auth_source` 决定 `PrincipalKind`，APIKey 一律携带 `permissions` 与绑定 agent；
  手搓身份字典缺 `auth_source` 时沿用既有 user 语义。
- `resolveAccessContext`：部门取数走 `knowledge.access_scope.departmentScope` 单源，
  再转换为 `DepartmentFacts`（转换单源；`restricted=False`/无部门 → `None` 不受限）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, FrozenSet, Optional

from neurova.core.tenant_scope import resolve_tenant
from neurova.security.access_policy import (
    AccessContext,
    DepartmentFacts,
    PrincipalFacts,
    PrincipalKind,
)
from neurova.security.decision import PermissionMode


def _identityField(identity: Any, key: str, default: Any = "") -> Any:
    if isinstance(identity, Mapping):
        return identity.get(key, default)
    if identity is None:
        return default
    return getattr(identity, key, default)


def principalKindFor(authSource: Any) -> PrincipalKind:
    """auth_source → PrincipalKind（仅映射既有契约值，不猜权限）。"""
    source = str(authSource or "").strip().lower()
    if source == "api_key":
        return PrincipalKind.API_KEY
    if source == "service_token":
        return PrincipalKind.SERVICE
    if source in ("default", "anonymous"):
        return PrincipalKind.ANONYMOUS
    return PrincipalKind.USER


def principalFromIdentity(
    identity: Any,
    *,
    reviewerCategories: FrozenSet[str] = frozenset(),
) -> PrincipalFacts:
    """把身份字典/对象映射为 `PrincipalFacts`（纯映射，不触存储）。"""
    if identity is None:
        authSource = "default"
    else:
        authSource = str(_identityField(identity, "auth_source", "") or "").strip()
        if not authSource:
            authSource = "jwt"
    kind = principalKindFor(authSource)
    rawRole = _identityField(identity, "role", "user")
    role = str("user" if rawRole is None else rawRole)
    rawPermissions = _identityField(identity, "permissions", None)
    if rawPermissions is None:
        permissions: FrozenSet[str] = frozenset()
    elif isinstance(rawPermissions, str):
        permissions = frozenset({rawPermissions} if rawPermissions else set())
    else:
        permissions = frozenset(str(p) for p in rawPermissions if str(p))
    boundAgent = ""
    if kind is PrincipalKind.API_KEY:
        boundAgent = str(_identityField(identity, "agent_id", "") or "")
    return PrincipalFacts(
        kind=kind,
        userId=str(_identityField(identity, "user_id", "") or ""),
        username=str(_identityField(identity, "username", "") or ""),
        role=role,
        tenantId=str(resolve_tenant(identity)),
        authSource=authSource,
        apiKeyPermissions=permissions,
        apiKeyBoundAgentId=boundAgent,
        reviewerCategories=frozenset(str(c) for c in reviewerCategories),
    )


def departmentFactsFromScope(scope: Optional[Mapping[str, Any]]) -> Optional[DepartmentFacts]:
    """`resolveUserDepartment` 返回的受限作用域 dict → `DepartmentFacts`。

    非受限/无部门 → None（既有缺省：不受限）；受限时白名单为空元组表示全不可见，
    不可当作"不过滤"（与 resolveUserDepartment/access_scope 语义一致）。
    """
    if not scope or not bool(scope.get("restricted")):
        return None
    allowed = tuple(str(c) for c in (scope.get("allowed_categories") or []))
    return DepartmentFacts(restricted=True, allowedCategories=allowed)


def resolveAccessContext(
    identity: Any,
    *,
    permissionMode: PermissionMode = PermissionMode.BUILD,
    orgCeiling: Optional[PermissionMode] = None,
) -> AccessContext:
    """请求级访问上下文：部门事实取数单源（access_scope.departmentScope）。"""
    from neurova.knowledge.access_scope import departmentScope

    department = departmentFactsFromScope(departmentScope(identity))
    return AccessContext(
        department=department,
        permissionMode=permissionMode,
        orgCeiling=orgCeiling,
    )
