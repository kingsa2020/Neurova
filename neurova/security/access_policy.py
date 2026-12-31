# -*- coding: utf-8 -*-
"""统一访问策略：唯一裁决纯函数（specs/2026-12-31-租户与权限单一执行点设计.md §4.4）。

纪律：
- **纯函数、零 I/O**：不 import 存储/认证/HTTP 模块，不读环境变量；所有事实由适配层
  （principal_resolver / 既有 resolveUserDepartment / agent_access 取数）装进 frozen
  dataclass 后传入。同一输入恒同输出。
- 裁决值复用 `GovernanceDecision`（security/decision.py 单源），不新造枚举。
- 规则顺序固定（R1..R8，DENY 优先）：租户门 → admin → APIKey 作用域 → 部门分类白名单
  → 知识归属/可见性 → Agent 属主/部门门 → 角色门；工具模式变换走同模块
  `applyPermissionMode`。
- 本实现首批逐条复刻现有判据（含 legacy 宽松缺省；D-1 拍板保持兼容），不改任何
  allow/deny 结果；错误中文文案由适配层按 reasonCodes 映射，不进纯函数。
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Any, FrozenSet, Optional, Tuple, Union

from neurova.knowledge.share_segment import tenantSegment
from neurova.security.decision import (
    APPROVAL_MODE_AUTO_APPROVE,
    APPROVAL_MODE_INTERACTIVE,
    GovernanceDecision,
    PermissionMode,
)


class AccessPolicyError(ValueError):
    """策略入参非法（类型不符/租户空/动作与资源不匹配）——不猜、不兜底。"""


class AccessAction(str, enum.Enum):
    """封闭动作集合（新增动作须同时补 §6.4 矩阵与测试）。"""

    # 知识/本体读
    VIEW_KNOWLEDGE = "knowledge:view"
    LIST_KNOWLEDGE = "knowledge:list"
    SEARCH_KNOWLEDGE = "knowledge:search"
    READ_PAGE = "knowledge:read_page"
    READ_KNOWLEDGE_FACT = "knowledge_fact:read"
    READ_ONTOLOGY = "ontology:read"
    # 知识写与审核
    MODIFY_KNOWLEDGE = "knowledge:modify"
    DELETE_KNOWLEDGE = "knowledge:delete"
    CATEGORIZE_KNOWLEDGE = "knowledge:categorize"
    REVIEW_KNOWLEDGE = "knowledge:review"
    # Agent 使用/管理
    USE_AGENT = "agent:use"
    READ_AGENT = "agent:read"
    # 管理面与工具面
    CHECK_ROLE = "system:check_role"
    MANAGE_SYSTEM = "system:manage"
    TOOL_CALL = "tool:call"


READ_ACTIONS: FrozenSet[AccessAction] = frozenset(
    {
        AccessAction.VIEW_KNOWLEDGE,
        AccessAction.LIST_KNOWLEDGE,
        AccessAction.SEARCH_KNOWLEDGE,
        AccessAction.READ_PAGE,
        AccessAction.READ_KNOWLEDGE_FACT,
        AccessAction.READ_ONTOLOGY,
    }
)
# 跨租户分享只读只覆盖知识条目（§8-E1）；事实/本体没有 shared_with 分享语义。
SHAREABLE_READ_ACTIONS: FrozenSet[AccessAction] = frozenset(
    {
        AccessAction.VIEW_KNOWLEDGE,
        AccessAction.LIST_KNOWLEDGE,
        AccessAction.SEARCH_KNOWLEDGE,
        AccessAction.READ_PAGE,
    }
)
WRITE_ACTIONS: FrozenSet[AccessAction] = frozenset(
    {
        AccessAction.MODIFY_KNOWLEDGE,
        AccessAction.DELETE_KNOWLEDGE,
        AccessAction.CATEGORIZE_KNOWLEDGE,
        AccessAction.REVIEW_KNOWLEDGE,
    }
)
AGENT_ACTIONS: FrozenSet[AccessAction] = frozenset(
    {AccessAction.USE_AGENT, AccessAction.READ_AGENT}
)
KNOWLEDGE_ACTIONS: FrozenSet[AccessAction] = READ_ACTIONS | WRITE_ACTIONS
ROLE_ACTIONS: FrozenSet[AccessAction] = frozenset(
    {AccessAction.CHECK_ROLE, AccessAction.MANAGE_SYSTEM}
)

# reasonCodes 封闭集合（新增须登记测试）——机器可读，文案映射交给适配层。
REASON_CODES: FrozenSet[str] = frozenset(
    {
        "ADMIN_ALLOW",
        "TENANT_SHARED_READ",
        "TENANT_MISMATCH",
        "CATEGORY_NOT_ALLOWED",
        "API_KEY_SCOPE_DENIED",
        "API_KEY_AGENT_MISMATCH",
        "NOT_VISIBLE",
        "NOT_OWNER",
        "REVIEWER_REQUIRED",
        "REVIEWER_ALLOW",
        "AGENT_OWNER_DENIED",
        "AGENT_DEPT_MISMATCH",
        "ROLE_REQUIRED",
        "ALLOWED",
        "MODE_DOWNGRADED",
        "PLAN_ASK",
        "TOOL_CALL_REQUIRES_MODE",
    }
)


class PrincipalKind(str, enum.Enum):
    USER = "user"
    API_KEY = "api_key"
    SERVICE = "service"
    ANONYMOUS = "anonymous"


@dataclass(frozen=True, slots=True)
class PrincipalFacts:
    """请求主体事实（由身份字典/APIKey/部门解析适配层装填，纯函数只消费）。"""

    kind: PrincipalKind
    userId: str
    username: str
    role: str  # 唯一管理员判据：role == "admin"（既有口径，admin 仅在自身租户内全量）
    tenantId: str
    authSource: str = "jwt"
    apiKeyPermissions: FrozenSet[str] = frozenset()
    apiKeyBoundAgentId: str = ""
    reviewerCategories: FrozenSet[str] = frozenset()


@dataclass(frozen=True, slots=True)
class DepartmentFacts:
    """部门分类作用域（与 resolveUserDepartment 返回值同语义，已由适配层对表注册表）。"""

    restricted: bool
    allowedCategories: Tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class KnowledgeResource:
    """知识条目/页面/事实/本体资源事实。

    `tenantId` 必须是已按 resolve_tenant 归一的行租户（缺省 default）；`category`
    保持原值（R4 用原值比较，复核 R5 按 normalizeCategoryId 口径 strip+lower）。
    """

    tenantId: str
    category: str = ""
    visibility: str = ""  # "public" / "private" / ""
    ownerUserId: str = ""
    sharedWith: Tuple[str, ...] = ()
    pagePendingReview: bool = False


@dataclass(frozen=True, slots=True)
class AgentResource:
    """Agent 访问事实；`tenantId` 为请求者/说话人租户（部门根），Agent 绑定部门用 deptRootId。"""

    tenantId: str
    agentId: str
    ownerUserId: Optional[str] = None
    deptRootId: Optional[str] = None


@dataclass(frozen=True, slots=True)
class RoleResource:
    """角色门资源（require_role/require_admin 等价面）。"""

    tenantId: str
    requiredRole: str = "admin"


AccessResource = Union[KnowledgeResource, AgentResource, RoleResource]


@dataclass(frozen=True, slots=True)
class AccessContext:
    """请求级访问上下文：部门事实 + 模式（模式语义变换在 applyPermissionMode）。"""

    department: Optional[DepartmentFacts] = None
    permissionMode: PermissionMode = PermissionMode.BUILD
    orgCeiling: Optional[PermissionMode] = None


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    decision: GovernanceDecision
    reasonCodes: Tuple[str, ...]
    obligations: FrozenSet[str] = frozenset()
    matchedRule: str = ""

    @property
    def allowed(self) -> bool:
        return self.decision is GovernanceDecision.ALLOW


def _allow(reasonCode: str, rule: str, *, obligations: FrozenSet[str] = frozenset()) -> PolicyDecision:
    if reasonCode not in REASON_CODES:
        raise AccessPolicyError("unregistered_reason_code:%s" % reasonCode)
    return PolicyDecision(GovernanceDecision.ALLOW, (reasonCode,), obligations, rule)


def _deny(reasonCode: str, rule: str) -> PolicyDecision:
    if reasonCode not in REASON_CODES:
        raise AccessPolicyError("unregistered_reason_code:%s" % reasonCode)
    return PolicyDecision(GovernanceDecision.DENY, (reasonCode,), frozenset(), rule)


def _requireNonEmpty(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise AccessPolicyError("%s_required" % label)
    return text


def _apiPermissionFor(action: AccessAction) -> str:
    if action in READ_ACTIONS:
        return "read"
    if action in WRITE_ACTIONS or action in AGENT_ACTIONS:
        return "write"
    return "*"


def _knowledgeViewDecision(principal: PrincipalFacts, resource: KnowledgeResource) -> PolicyDecision:
    if resource.visibility == "public":
        return _allow("ALLOWED", "R5")
    uid = str(principal.userId or "")
    if uid and (resource.ownerUserId == uid or uid in resource.sharedWith):
        return _allow("ALLOWED", "R5")
    return _deny("NOT_VISIBLE", "R5")


def _knowledgeOwnerDecision(principal: PrincipalFacts, resource: KnowledgeResource) -> PolicyDecision:
    uid = str(principal.userId or "")
    if uid and resource.ownerUserId == uid:
        return _allow("ALLOWED", "R5")
    return _deny("NOT_OWNER", "R5")


def _knowledgeReviewDecision(principal: PrincipalFacts, resource: KnowledgeResource) -> PolicyDecision:
    # normalizeCategoryId 口径：去首尾空白、小写（categories_registry.py:47）。
    category = str(resource.category or "").strip().lower()
    if not category:
        return _deny("REVIEWER_REQUIRED", "R5")
    if category in principal.reviewerCategories:
        return _allow("ALLOWED", "R5")
    return _deny("REVIEWER_REQUIRED", "R5")


def _decideKnowledge(
    action: AccessAction, principal: PrincipalFacts, resource: KnowledgeResource
) -> PolicyDecision:
    if action in (AccessAction.VIEW_KNOWLEDGE, AccessAction.LIST_KNOWLEDGE, AccessAction.SEARCH_KNOWLEDGE):
        return _knowledgeViewDecision(principal, resource)
    if action in (AccessAction.MODIFY_KNOWLEDGE, AccessAction.DELETE_KNOWLEDGE):
        return _knowledgeOwnerDecision(principal, resource)
    if action is AccessAction.CATEGORIZE_KNOWLEDGE:
        # 用户裁定 2026-11-09：分类仅对公共库设归属门；私有/共享条目可见即可改分类。
        if resource.visibility == "public":
            return _knowledgeOwnerDecision(principal, resource)
        return _knowledgeViewDecision(principal, resource)
    if action is AccessAction.REVIEW_KNOWLEDGE:
        return _knowledgeReviewDecision(principal, resource)
    if action is AccessAction.READ_PAGE:
        base = _knowledgeViewDecision(principal, resource)
        if base.allowed:
            return base
        # 审核员读本分类 pending 提交：只限 pending，决策后收回（_canViewPage 语义）。
        if resource.pagePendingReview:
            review = _knowledgeReviewDecision(principal, resource)
            if review.allowed:
                return _allow("REVIEWER_ALLOW", "R5")
        return base
    if action in (AccessAction.READ_KNOWLEDGE_FACT, AccessAction.READ_ONTOLOGY):
        return _allow("ALLOWED", "R5")
    raise AccessPolicyError("action_resource_mismatch:%s" % action.value)


def _decideAgent(principal: PrincipalFacts, resource: AgentResource) -> PolicyDecision:
    owner = str(resource.ownerUserId or "").strip()
    uid = str(principal.userId or "")
    # 无主（含 default）仅 admin —— admin 已在 R2 放行，这里只剩拒绝。
    if not owner or owner != uid:
        return _deny("AGENT_OWNER_DENIED", "R6")
    if resource.deptRootId and principal.tenantId != resource.deptRootId:
        return _deny("AGENT_DEPT_MISMATCH", "R6")
    return _allow("ALLOWED", "R6")


def decideAccess(
    *,
    action: AccessAction,
    principal: PrincipalFacts,
    resource: AccessResource,
    context: AccessContext,
) -> PolicyDecision:
    """唯一数据/Agent 访问裁决入口（纯函数；规则顺序与 §4.4.3 表一致）。"""
    if not isinstance(action, AccessAction):
        raise AccessPolicyError("action_type")
    if not isinstance(principal, PrincipalFacts):
        raise AccessPolicyError("principal_facts")
    if not isinstance(context, AccessContext):
        raise AccessPolicyError("access_context")
    if action is AccessAction.TOOL_CALL:
        raise AccessPolicyError("tool_call_requires_permission_mode")
    if not isinstance(resource, (KnowledgeResource, AgentResource, RoleResource)):
        raise AccessPolicyError("resource_facts")

    principalTenant = _requireNonEmpty(principal.tenantId, "principal_tenant")
    resourceTenant = _requireNonEmpty(resource.tenantId, "resource_tenant")

    if isinstance(resource, KnowledgeResource) and action not in KNOWLEDGE_ACTIONS:
        raise AccessPolicyError("action_resource_mismatch:%s" % action.value)
    if isinstance(resource, AgentResource) and action not in AGENT_ACTIONS:
        raise AccessPolicyError("action_resource_mismatch:%s" % action.value)
    if isinstance(resource, RoleResource) and action not in ROLE_ACTIONS:
        raise AccessPolicyError("action_resource_mismatch:%s" % action.value)

    # R1 租户门（先于角色；admin 不跨租户）
    if resourceTenant != principalTenant:
        shareAllows = (
            isinstance(resource, KnowledgeResource)
            and action in SHAREABLE_READ_ACTIONS
            and tenantSegment(principalTenant) in resource.sharedWith
        )
        if shareAllows:
            return _allow("TENANT_SHARED_READ", "R1", obligations=frozenset({"read_only"}))
        return _deny("TENANT_MISMATCH", "R1")

    # R2 同租户 admin：全量（跳过部门白名单与属主门）
    if principal.role == "admin":
        return _allow("ADMIN_ALLOW", "R2")

    # R3 APIKey 作用域（写/读权限 + 绑定 agent）
    if principal.kind is PrincipalKind.API_KEY:
        required = _apiPermissionFor(action)
        perms = principal.apiKeyPermissions
        if "*" not in perms and required not in perms:
            return _deny("API_KEY_SCOPE_DENIED", "R3")
        if (
            isinstance(resource, AgentResource)
            and principal.apiKeyBoundAgentId
            and principal.apiKeyBoundAgentId != resource.agentId
        ):
            return _deny("API_KEY_AGENT_MISMATCH", "R3")

    # R4 部门分类白名单（非 admin；先于归属；department=None / restricted=False 跳过）
    if isinstance(resource, KnowledgeResource):
        department = context.department
        if department is not None and department.restricted:
            if str(resource.category or "") not in set(department.allowedCategories):
                return _deny("CATEGORY_NOT_ALLOWED", "R4")

    # R5 知识归属/可见性
    if isinstance(resource, KnowledgeResource):
        return _decideKnowledge(action, principal, resource)

    # R6 Agent 属主/部门门
    if isinstance(resource, AgentResource):
        return _decideAgent(principal, resource)

    # R7 角色门
    if action in ROLE_ACTIONS:
        if principal.role == resource.requiredRole:
            return _allow("ALLOWED", "R7")
        return _deny("ROLE_REQUIRED", "R7")

    raise AccessPolicyError("unhandled_action:%s" % action.value)


def applyPermissionMode(
    mode: PermissionMode,
    base: GovernanceDecision,
    *,
    isReadOnly: bool = False,
    isFileEditTool: bool = False,
) -> GovernanceDecision:
    """权限模式落裁决（复刻 tool_governance._applyPermissionMode 语义，纯函数）。

    - BUILD/AUTO：原样（AUTO 预留按 BUILD 走）；
    - YOLO：ASK→ALLOW；
    - EDIT：仅文件编辑三件套 ASK→ALLOW；
    - PLAN：非只读操作 ALLOW→ASK；
    - GUARDED：裁决不变（差异在治理侧强制语法门）；
    - DENY/SANDBOX：任何模式恒不放宽。
    """
    if not isinstance(mode, PermissionMode):
        raise AccessPolicyError("permission_mode_type")
    if not isinstance(base, GovernanceDecision):
        raise AccessPolicyError("governance_decision_type")
    if mode is PermissionMode.AUTO or mode is PermissionMode.BUILD:
        return base
    if base in (GovernanceDecision.DENY, GovernanceDecision.SANDBOX):
        return base
    if mode is PermissionMode.YOLO and base is GovernanceDecision.ASK:
        return GovernanceDecision.ALLOW
    if mode is PermissionMode.EDIT and base is GovernanceDecision.ASK and isFileEditTool:
        return GovernanceDecision.ALLOW
    if mode is PermissionMode.PLAN and base is GovernanceDecision.ALLOW and not isReadOnly:
        return GovernanceDecision.ASK
    return base


# ── 权限模式纯代数（原 permission_mode.py 迁入；permission_mode 只留 ContextVar/取数） ──

#: 限制强度序（大=更严）：限制型父模式据此把子代理的宽模式压回来
_STRICTNESS = {
    PermissionMode.PLAN: 4,
    PermissionMode.GUARDED: 3,
    PermissionMode.BUILD: 2,
    PermissionMode.EDIT: 1,
    PermissionMode.YOLO: 0,
}

#: edit 模式免确认面：工作区文件编辑三件套（删除不享受——删除是破坏性操作）
FILE_EDIT_TOOLS = frozenset({"file_write", "file_create", "file_edit"})


def inheritPermissionMode(parent: PermissionMode, child: PermissionMode) -> PermissionMode:
    """子代理模式继承：限制型父（plan/guarded）只收窄不升级；其余父模式不追紧。"""
    if parent in (PermissionMode.PLAN, PermissionMode.GUARDED):
        # child 比 parent 更宽（限制序更小）⇒ 压回 parent
        if _STRICTNESS[child] < _STRICTNESS[parent]:
            return parent
    return child


def applyOrgCeiling(mode: PermissionMode, ceiling: Optional[PermissionMode]) -> PermissionMode:
    """按 _STRICTNESS 序封顶：mode 比 ceiling 宽松（strictness 更小）→ 返回 ceiling；
    否则原样。ceiling None → 原样。只收紧、不放宽。

    AUTO 预留档不作为封顶结果启用：ceiling 为 AUTO 时按其既定语义落 BUILD；
    mode 为 AUTO 时按 BUILD 参与比较，比天花板严则按契约原样返回。
    """
    if ceiling is None:
        return mode
    if ceiling is PermissionMode.AUTO:
        ceiling = PermissionMode.BUILD
    modeRank = (
        _STRICTNESS[PermissionMode.BUILD]
        if mode is PermissionMode.AUTO
        else _STRICTNESS[mode]
    )
    if modeRank < _STRICTNESS[ceiling]:
        return ceiling
    return mode


def delegateMode(
    parent: PermissionMode,
    child: PermissionMode,
    *,
    ceiling: Optional[PermissionMode] = None,
) -> PermissionMode:
    """派活链单入口：先 inheritPermissionMode(parent, child)，再 applyOrgCeiling(·, ceiling)。"""
    return applyOrgCeiling(inheritPermissionMode(parent, child), ceiling)


def approvalModeToPermission(mode: str) -> PermissionMode:
    """旧审批模式映射进 PermissionMode（D-F 拍板：映射、不并存，不建第二套枚举）：

    interactive（审批链要人审）→ GUARDED；
    auto_approve（自动放行例行操作）→ BUILD；
    未知/空 → GUARDED（保守缺省）。永不返回未实现的 AUTO 档。
    """
    normalized = str(mode or "").strip().lower()
    if normalized == APPROVAL_MODE_AUTO_APPROVE:
        return PermissionMode.BUILD
    if normalized == APPROVAL_MODE_INTERACTIVE:
        return PermissionMode.GUARDED
    return PermissionMode.GUARDED


def neuacpPermissionToPermission(permission_mode: str) -> PermissionMode:
    """外部成员 executor.permission_mode 映射（协议值 "chain"（审批链）| "auto"（仅 L0））：

    chain → GUARDED；auto → BUILD（AUTO 枚举未实现，不启用）；
    未知/空 → GUARDED（保守）。永不返回未实现的 AUTO 档。
    """
    if str(permission_mode or "").strip().lower() == "auto":
        return PermissionMode.BUILD
    return PermissionMode.GUARDED