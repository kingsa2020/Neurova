# -*- coding: utf-8 -*-
"""知识/事实读面来源权限单源（UO-3）。

纪律：**不造第二套 ACL**——来源范围只从既有边界派生：
- 租户 = 请求身份 tenant（tenant_sql_where / resolve_tenant 已单源）；
- Agent = 平台唯一属主门 `can_access_agent` + `agentOwnerById`（本模块
  `resolveReadAgent` 是解析单源；MCP 本体面 `_agentIdOf` 委托这里）；
- 部门/分类 = 既有部门分类白名单 `resolveUserDepartment`（repository 的
  `_departmentScope` 委托这里的 `departmentScope`）；
- 来源分类 = 企业源描述符可选 `category`，摄取时写进事实既有 `category` 列。

本模块零存储、零新表；读面只调用这些判据并在检索前裁剪。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def departmentScope(user: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """部门分类作用域：仅受限部门返回 dict（含 allowed_categories），否则 None。

    无 username / 解析失败一律 None（不猜部门）——与既有读面缺省语义一致。
    """
    username = str((user or {}).get("username") or "")
    if not username:
        return None
    try:
        from neurova.auth.user_group_model import resolveUserDepartment

        dept = resolveUserDepartment(username)
    except Exception:  # noqa: BLE001 - 依赖面不可用即按不受限（不猜部门）
        return None
    return dept if dept.get("restricted") else None


def allowedCategories(user: Optional[Dict[str, Any]]) -> Optional[List[str]]:
    """调用者可读分类白名单：None=不受限（管理员/无部门/未启用白名单）；
    空列表=受限且无任何可见分类（不能当不受限）。"""
    if str((user or {}).get("role") or "") == "admin":
        return None
    scope = departmentScope(user)
    if scope is None:
        return None
    return [str(c) for c in (scope.get("allowed_categories") or []) if str(c)]


def categoryAllowed(category: Any, allowed: Optional[List[str]]) -> bool:
    """事实业务分类是否在调用者可见分类内（allowed=None 不受限；决策委托 AccessPolicy）。"""
    from neurova.security.access_policy import (
        AccessAction,
        AccessContext,
        DepartmentFacts,
        KnowledgeResource,
        PrincipalFacts,
        PrincipalKind,
        decideAccess,
    )

    principal = PrincipalFacts(
        kind=PrincipalKind.USER,
        userId="",
        username="",
        role="user",
        tenantId="default",
    )
    if allowed is None:
        context = AccessContext()
    else:
        context = AccessContext(
            department=DepartmentFacts(
                restricted=True,
                allowedCategories=tuple(str(c) for c in allowed if str(c)),
            )
        )
    resource = KnowledgeResource(tenantId="default", category=str(category or ""))
    return decideAccess(
        action=AccessAction.READ_KNOWLEDGE_FACT,
        principal=principal,
        resource=resource,
        context=context,
    ).allowed


def sourceCategory(descriptor: Optional[Dict[str, Any]]) -> str:
    """企业源描述符声明的来源分类（缺省空串；不猜）。"""
    return str((descriptor or {}).get("category") or "").strip()


def resolveReadAgent(user: Optional[Dict[str, Any]], agentId: Optional[str] = None,
                     *, deniedError: Any = None) -> str:
    """解析可读 Agent 域：复用统一策略属主门，越权即抛（默认 PermissionError）。

    target 取显式 agentId > 身份自带 agent_id > "default"；与既有 MCP
    `_agentIdOf` 语义一致（本函数是该判据唯一实现）。
    """
    from neurova.api.agent_access import agentOwnerById
    from neurova.security.access_policy import (
        AccessAction,
        AccessContext,
        AgentResource,
        decideAccess,
    )
    from neurova.security.principal_resolver import principalFromIdentity

    target = str(agentId or (user or {}).get("agent_id") or "default").strip() or "default"
    principal = principalFromIdentity(user)
    decision = decideAccess(
        action=AccessAction.READ_AGENT,
        principal=principal,
        resource=AgentResource(
            tenantId=principal.tenantId,
            agentId=target,
            ownerUserId=agentOwnerById(target),
            deptRootId=None,
        ),
        context=AccessContext(),
    )
    if not decision.allowed:
        message = "无权访问 Agent『%s』（仅属主或管理员可操作）" % target
        if deniedError is not None:
            raise deniedError(message)
        raise PermissionError(message)
    return target
