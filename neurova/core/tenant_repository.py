# -*- coding: utf-8 -*-
"""租户分区仓储基类（specs/2026-12-31 §4.3，Batch 0）。

所有租户分区仓储/查询构造器**构造期必传** keyword-only `TenantScope`：
- 不接受默认值；不是 TenantScope 实例直接 TypeError；
- 没有跨租户"上帝 scope"（admin 也只在自身租户内生效）；
- 公开方法不得再收 tenantId/user 覆盖绑定 scope（守卫测试钉住）。

本批只提供基类与异常；具体仓储（KnowledgeFactRepository 等）在 Batch 3 落地。
"""

from __future__ import annotations

from typing import Any

from neurova.core.tenant_scope import TenantScope, TenantScopeError


class TenantScopeMismatch(TenantScopeError):
    """调用方传入的租户与仓储绑定的 scope 不一致（fail-closed）。"""


class TenantScopedRepository:
    """租户绑定仓储基类：子类必须显式调用 `super().__init__(scope=scope)`。"""

    def __init__(self, *, scope: TenantScope) -> None:
        if not isinstance(scope, TenantScope):
            raise TypeError("TenantScope is required")
        self._scope = scope

    @property
    def scope(self) -> TenantScope:
        return self._scope

    def requireSameScope(self, other: Any) -> None:
        """校验另一作用域/身份字典与绑定 scope 一致；不一致抛 TenantScopeMismatch。"""
        candidate = other if isinstance(other, TenantScope) else TenantScope.fromIdentity(other)
        if candidate.tenantId != self._scope.tenantId:
            raise TenantScopeMismatch(
                "tenant_scope_mismatch:%s!=%s" % (self._scope.tenantId, candidate.tenantId)
            )