# -*- coding: utf-8 -*-
"""AccessPolicy 唯一裁决入口行为矩阵（specs/2026-12-31 §4.4/§6.4，Batch 0）。"""

from __future__ import annotations

import pytest

from neurova.security.access_policy import (
    REASON_CODES,
    AccessAction,
    AccessContext,
    AccessPolicyError,
    AgentResource,
    DepartmentFacts,
    KnowledgeResource,
    PrincipalFacts,
    PrincipalKind,
    RoleResource,
    applyPermissionMode,
    decideAccess,
)
from neurova.security.decision import GovernanceDecision, PermissionMode


def principal(**overrides):
    base = dict(
        kind=PrincipalKind.USER,
        userId="1",
        username="alice",
        role="user",
        tenantId="default",
        authSource="jwt",
    )
    base.update(overrides)
    return PrincipalFacts(**base)


def admin(**overrides):
    base = dict(role="admin", userId="9", username="admin")
    base.update(overrides)
    return principal(**base)


def knowledge(**overrides):
    base = dict(
        tenantId="default",
        category="general",
        visibility="private",
        ownerUserId="1",
        sharedWith=(),
    )
    base.update(overrides)
    return KnowledgeResource(**base)


def context(**overrides):
    base = dict(department=None, permissionMode=PermissionMode.BUILD)
    base.update(overrides)
    return AccessContext(**base)


RESTRICTED_RND = DepartmentFacts(restricted=True, allowedCategories=("rnd",))


def assertDecision(result, decision, reason=None):
    assert result.decision is decision, result
    assert set(result.reasonCodes) <= REASON_CODES
    if reason is not None:
        assert result.reasonCodes == (reason,), result


# ---------------------------------------------------------------------------
# R1 租户门（先于角色；跨租户分享只读）
# ---------------------------------------------------------------------------

def test_tenantMismatchDeniesOwnerLikeUser():
    r = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal(tenantId="tenant-a", userId="1"),
        resource=knowledge(tenantId="tenant-b", ownerUserId="1", visibility="public"),
        context=context(),
    )
    assertDecision(r, GovernanceDecision.DENY, "TENANT_MISMATCH")


def test_tenantMismatchDeniesAdminToo():
    r = decideAccess(
        action=AccessAction.MODIFY_KNOWLEDGE,
        principal=admin(tenantId="tenant-a", userId="9"),
        resource=knowledge(tenantId="tenant-b", ownerUserId="9"),
        context=context(),
    )
    assertDecision(r, GovernanceDecision.DENY, "TENANT_MISMATCH")


def test_crossTenantExplicitShareAllowsReadOnly():
    shared = knowledge(
        tenantId="tenant-b",
        ownerUserId="owner-b",
        visibility="private",
        sharedWith=("tenant:tenant-a",),
    )
    for action in (
        AccessAction.VIEW_KNOWLEDGE,
        AccessAction.LIST_KNOWLEDGE,
        AccessAction.SEARCH_KNOWLEDGE,
        AccessAction.READ_PAGE,
    ):
        r = decideAccess(
            action=action,
            principal=principal(tenantId="tenant-a", userId="1"),
            resource=shared,
            context=context(),
        )
        assertDecision(r, GovernanceDecision.ALLOW, "TENANT_SHARED_READ")
        assert "read_only" in r.obligations


def test_crossTenantShareDoesNotAllowWrite():
    shared = knowledge(tenantId="tenant-b", ownerUserId="owner-b", sharedWith=("tenant:tenant-a",))
    for action in (
        AccessAction.MODIFY_KNOWLEDGE,
        AccessAction.DELETE_KNOWLEDGE,
        AccessAction.CATEGORIZE_KNOWLEDGE,
        AccessAction.REVIEW_KNOWLEDGE,
    ):
        r = decideAccess(
            action=action,
            principal=principal(tenantId="tenant-a", userId="1"),
            resource=shared,
            context=context(),
        )
        assertDecision(r, GovernanceDecision.DENY, "TENANT_MISMATCH")


def test_factAndOntologyReadDoNotAcceptShareException():
    shared = knowledge(tenantId="tenant-b", sharedWith=("tenant:tenant-a",), category="rnd")
    for action in (AccessAction.READ_KNOWLEDGE_FACT, AccessAction.READ_ONTOLOGY):
        r = decideAccess(
            action=action,
            principal=principal(tenantId="tenant-a"),
            resource=shared,
            context=context(),
        )
        assertDecision(r, GovernanceDecision.DENY, "TENANT_MISMATCH")


# ---------------------------------------------------------------------------
# R2 admin（同租户全量，跳过白名单/归属）
# ---------------------------------------------------------------------------

def test_sameTenantAdminAllowedEvenWithRestrictedDepartment():
    r = decideAccess(
        action=AccessAction.MODIFY_KNOWLEDGE,
        principal=admin(tenantId="t1"),
        resource=knowledge(tenantId="t1", ownerUserId="someone-else", category="secret"),
        context=context(department=DepartmentFacts(restricted=True, allowedCategories=())),
    )
    assertDecision(r, GovernanceDecision.ALLOW, "ADMIN_ALLOW")


def test_adminCanReviewOutsideReviewerList():
    r = decideAccess(
        action=AccessAction.REVIEW_KNOWLEDGE,
        principal=admin(tenantId="t1"),
        resource=knowledge(tenantId="t1", category="rnd"),
        context=context(),
    )
    assertDecision(r, GovernanceDecision.ALLOW, "ADMIN_ALLOW")


# ---------------------------------------------------------------------------
# R3 APIKey 作用域
# ---------------------------------------------------------------------------

def apiKey(permissions, bound="", **overrides):
    base = dict(
        kind=PrincipalKind.API_KEY,
        authSource="api_key",
        role="user",
        userId="7",
        username="apikey:ci",
        apiKeyPermissions=frozenset(permissions),
        apiKeyBoundAgentId=bound,
    )
    base.update(overrides)
    return principal(**base)


def test_apiKeyReadAllowsReadDeniesWrite():
    key = apiKey({"read"})
    res = knowledge(ownerUserId="7")
    assertDecision(
        decideAccess(action=AccessAction.VIEW_KNOWLEDGE, principal=key, resource=res, context=context()),
        GovernanceDecision.ALLOW,
    )
    assertDecision(
        decideAccess(action=AccessAction.MODIFY_KNOWLEDGE, principal=key, resource=res, context=context()),
        GovernanceDecision.DENY,
        "API_KEY_SCOPE_DENIED",
    )


def test_apiKeyWildcardAllowsEverythingWithinOwnershipAndTenant():
    key = apiKey({"*"}, reviewerCategories=frozenset({"general"}))
    res = knowledge(ownerUserId="7", visibility="public")
    for action in (
        AccessAction.VIEW_KNOWLEDGE,
        AccessAction.MODIFY_KNOWLEDGE,
        AccessAction.CATEGORIZE_KNOWLEDGE,
        AccessAction.REVIEW_KNOWLEDGE,
    ):
        r = decideAccess(action=action, principal=key, resource=res, context=context())
        assert r.decision is GovernanceDecision.ALLOW, (action, r)


def test_apiKeyBoundAgentMustMatch():
    agentRes = AgentResource(tenantId="default", agentId="agent-x", ownerUserId="7")
    ok = apiKey({"write"}, bound="agent-x")
    assert decideAccess(
        action=AccessAction.USE_AGENT, principal=ok, resource=agentRes, context=context()
    ).decision is GovernanceDecision.ALLOW

    bad = apiKey({"write"}, bound="agent-y")
    assertDecision(
        decideAccess(action=AccessAction.USE_AGENT, principal=bad, resource=agentRes, context=context()),
        GovernanceDecision.DENY,
        "API_KEY_AGENT_MISMATCH",
    )


def test_apiKeyStillSubjectToDepartmentWhitelistAndOwnership():
    key = apiKey({"write"}, username="apikey:ci")
    res = knowledge(ownerUserId="7", category="finance")
    r = decideAccess(
        action=AccessAction.MODIFY_KNOWLEDGE,
        principal=key,
        resource=res,
        context=context(department=RESTRICTED_RND),
    )
    assertDecision(r, GovernanceDecision.DENY, "CATEGORY_NOT_ALLOWED")


# ---------------------------------------------------------------------------
# R4 部门分类白名单（先于归属；restricted 空列表=全不可见）
# ---------------------------------------------------------------------------

def test_departmentRestrictedBlocksOutsideCategoryEvenForOwner():
    r = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal(),
        resource=knowledge(category="finance", ownerUserId="1"),
        context=context(department=RESTRICTED_RND),
    )
    assertDecision(r, GovernanceDecision.DENY, "CATEGORY_NOT_ALLOWED")


def test_departmentRestrictedAllowsInsideCategory():
    r = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal(),
        resource=knowledge(category="rnd", ownerUserId="1"),
        context=context(department=RESTRICTED_RND),
    )
    assert r.decision is GovernanceDecision.ALLOW


def test_departmentRestrictedEmptyListDeniesEverything():
    r = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal(),
        resource=knowledge(category="rnd", visibility="public"),
        context=context(department=DepartmentFacts(restricted=True, allowedCategories=())),
    )
    assertDecision(r, GovernanceDecision.DENY, "CATEGORY_NOT_ALLOWED")


def test_departmentUnrestrictedIgnoresAllowedCategories():
    r = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal(),
        resource=knowledge(category="finance", visibility="public"),
        context=context(department=DepartmentFacts(restricted=False, allowedCategories=("rnd",))),
    )
    assert r.decision is GovernanceDecision.ALLOW


def test_departmentNoneIsLegacyUnrestricted():
    r = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal(),
        resource=knowledge(category="whatever", visibility="public"),
        context=context(department=None),
    )
    assert r.decision is GovernanceDecision.ALLOW


# ---------------------------------------------------------------------------
# R5 知识归属/可见性（逐条对齐 repository.can_* 语义）
# ---------------------------------------------------------------------------

def test_privateViewAllowedForOwnerAndSharedUser():
    res = knowledge(visibility="private", ownerUserId="1", sharedWith=("2",))
    assert decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE, principal=principal(userId="1"), resource=res, context=context()
    ).decision is GovernanceDecision.ALLOW
    assert decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE, principal=principal(userId="2"), resource=res, context=context()
    ).decision is GovernanceDecision.ALLOW
    assertDecision(
        decideAccess(
            action=AccessAction.VIEW_KNOWLEDGE, principal=principal(userId="3"), resource=res, context=context()
        ),
        GovernanceDecision.DENY,
        "NOT_VISIBLE",
    )


def test_publicViewAllowedForAnyoneInTenant():
    r = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal(userId="stranger"),
        resource=knowledge(visibility="public", ownerUserId="1"),
        context=context(),
    )
    assert r.decision is GovernanceDecision.ALLOW


def test_emptyUserIdNeverMatchesOwnerOrShare():
    res = knowledge(visibility="private", ownerUserId="", sharedWith=("",))
    assertDecision(
        decideAccess(action=AccessAction.VIEW_KNOWLEDGE, principal=principal(userId=""), resource=res, context=context()),
        GovernanceDecision.DENY,
        "NOT_VISIBLE",
    )


def test_modifyAndDeleteOnlyOwner():
    res = knowledge(ownerUserId="1")
    assert decideAccess(
        action=AccessAction.MODIFY_KNOWLEDGE, principal=principal(userId="1"), resource=res, context=context()
    ).decision is GovernanceDecision.ALLOW
    for action in (AccessAction.MODIFY_KNOWLEDGE, AccessAction.DELETE_KNOWLEDGE):
        assertDecision(
            decideAccess(action=action, principal=principal(userId="2"), resource=res, context=context()),
            GovernanceDecision.DENY,
            "NOT_OWNER",
        )


def test_categorizePublicRequiresOwnerButPrivateAllowsSharedViewer():
    public = knowledge(visibility="public", ownerUserId="1", sharedWith=("2",))
    assert decideAccess(
        action=AccessAction.CATEGORIZE_KNOWLEDGE, principal=principal(userId="1"), resource=public, context=context()
    ).decision is GovernanceDecision.ALLOW
    assertDecision(
        decideAccess(
            action=AccessAction.CATEGORIZE_KNOWLEDGE, principal=principal(userId="2"), resource=public, context=context()
        ),
        GovernanceDecision.DENY,
        "NOT_OWNER",
    )
    privateShared = knowledge(visibility="private", ownerUserId="1", sharedWith=("2",))
    assert decideAccess(
        action=AccessAction.CATEGORIZE_KNOWLEDGE,
        principal=principal(userId="2"),
        resource=privateShared,
        context=context(),
    ).decision is GovernanceDecision.ALLOW


def test_reviewRequiresCategoryReviewerAndNormalizesCategory():
    reviewer = principal(userId="5", reviewerCategories=frozenset({"rnd"}))
    res = knowledge(category=" RnD ")
    assert decideAccess(
        action=AccessAction.REVIEW_KNOWLEDGE, principal=reviewer, resource=res, context=context()
    ).decision is GovernanceDecision.ALLOW
    assertDecision(
        decideAccess(
            action=AccessAction.REVIEW_KNOWLEDGE,
            principal=principal(userId="5", reviewerCategories=frozenset({"finance"})),
            resource=knowledge(category="rnd"),
            context=context(),
        ),
        GovernanceDecision.DENY,
        "REVIEWER_REQUIRED",
    )


def test_reviewBlockedByDepartmentWhitelistBeforeReviewer():
    reviewer = principal(userId="5", reviewerCategories=frozenset({"rnd"}))
    r = decideAccess(
        action=AccessAction.REVIEW_KNOWLEDGE,
        principal=reviewer,
        resource=knowledge(category="finance"),
        context=context(department=RESTRICTED_RND),
    )
    assertDecision(r, GovernanceDecision.DENY, "CATEGORY_NOT_ALLOWED")


def test_pendingReviewAllowsReviewerToReadPageOnly():
    reviewer = principal(userId="5", reviewerCategories=frozenset({"rnd"}))
    pending = knowledge(category="rnd", visibility="private", ownerUserId="1", pagePendingReview=True)
    assertDecision(
        decideAccess(action=AccessAction.READ_PAGE, principal=reviewer, resource=pending, context=context()),
        GovernanceDecision.ALLOW,
        "REVIEWER_ALLOW",
    )
    nonPending = knowledge(category="rnd", visibility="private", ownerUserId="1", pagePendingReview=False)
    assertDecision(
        decideAccess(action=AccessAction.READ_PAGE, principal=reviewer, resource=nonPending, context=context()),
        GovernanceDecision.DENY,
        "NOT_VISIBLE",
    )
    assert decideAccess(
        action=AccessAction.READ_PAGE, principal=principal(userId="2"), resource=pending, context=context()
    ).decision is GovernanceDecision.DENY


def test_knowledgeFactAndOntologyReadAfterTenantAndCategory():
    allowedRes = knowledge(category="rnd")
    for action in (AccessAction.READ_ONTOLOGY, AccessAction.READ_KNOWLEDGE_FACT):
        assert decideAccess(
            action=action,
            principal=principal(),
            resource=allowedRes,
            context=context(department=RESTRICTED_RND),
        ).decision is GovernanceDecision.ALLOW
        assertDecision(
            decideAccess(
                action=action,
                principal=principal(),
                resource=knowledge(category="finance"),
                context=context(department=RESTRICTED_RND),
            ),
            GovernanceDecision.DENY,
            "CATEGORY_NOT_ALLOWED",
        )


# ---------------------------------------------------------------------------
# R6 Agent 属主/部门门
# ---------------------------------------------------------------------------

def test_agentOwnerRulesMatchCanAccessAgent():
    res = AgentResource(tenantId="dept-a", agentId="a1", ownerUserId="1", deptRootId="dept-a")
    assert decideAccess(
        action=AccessAction.USE_AGENT, principal=principal(tenantId="dept-a", userId="1"), resource=res, context=context()
    ).decision is GovernanceDecision.ALLOW
    assertDecision(
        decideAccess(
            action=AccessAction.USE_AGENT, principal=principal(tenantId="dept-a", userId="2"), resource=res, context=context()
        ),
        GovernanceDecision.DENY,
        "AGENT_OWNER_DENIED",
    )
    # 无主仅 admin
    noOwner = AgentResource(tenantId="dept-a", agentId="a1", ownerUserId=None, deptRootId="dept-a")
    assertDecision(
        decideAccess(
            action=AccessAction.USE_AGENT, principal=principal(tenantId="dept-a", userId="1"), resource=noOwner, context=context()
        ),
        GovernanceDecision.DENY,
        "AGENT_OWNER_DENIED",
    )
    assert decideAccess(
        action=AccessAction.USE_AGENT, principal=admin(tenantId="dept-a"), resource=noOwner, context=context()
    ).decision is GovernanceDecision.ALLOW


def test_agentDepartmentGateOnlyWhenBound():
    bound = AgentResource(tenantId="dept-b", agentId="a1", ownerUserId="1", deptRootId="dept-a")
    assertDecision(
        decideAccess(
            action=AccessAction.USE_AGENT, principal=principal(tenantId="dept-b", userId="1"), resource=bound, context=context()
        ),
        GovernanceDecision.DENY,
        "AGENT_DEPT_MISMATCH",
    )
    unbound = AgentResource(tenantId="dept-b", agentId="a1", ownerUserId="1", deptRootId=None)
    assert decideAccess(
        action=AccessAction.USE_AGENT, principal=principal(tenantId="dept-b", userId="1"), resource=unbound, context=context()
    ).decision is GovernanceDecision.ALLOW
    # admin 不设部门门（既有 _deptGate admin 早退）
    assert decideAccess(
        action=AccessAction.USE_AGENT, principal=admin(tenantId="dept-b"), resource=bound, context=context()
    ).decision is GovernanceDecision.ALLOW


# ---------------------------------------------------------------------------
# R7 角色门
# ---------------------------------------------------------------------------

def test_checkRoleSemanticsAndAdminBypass():
    roleRes = RoleResource(tenantId="default", requiredRole="admin")
    assertDecision(
        decideAccess(action=AccessAction.CHECK_ROLE, principal=principal(role="user"), resource=roleRes, context=context()),
        GovernanceDecision.DENY,
        "ROLE_REQUIRED",
    )
    assert decideAccess(
        action=AccessAction.CHECK_ROLE, principal=principal(role="admin"), resource=roleRes, context=context()
    ).decision is GovernanceDecision.ALLOW
    devRes = RoleResource(tenantId="default", requiredRole="developer")
    assert decideAccess(
        action=AccessAction.CHECK_ROLE, principal=principal(role="developer"), resource=devRes, context=context()
    ).decision is GovernanceDecision.ALLOW


# ---------------------------------------------------------------------------
# R8 权限模式落裁决（逐条复刻 tool_governance._applyPermissionMode）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "mode,base,isReadOnly,isFileEditTool,expected",
    [
        (PermissionMode.BUILD, GovernanceDecision.ALLOW, False, False, GovernanceDecision.ALLOW),
        (PermissionMode.AUTO, GovernanceDecision.ASK, False, False, GovernanceDecision.ASK),
        (PermissionMode.YOLO, GovernanceDecision.ASK, False, False, GovernanceDecision.ALLOW),
        (PermissionMode.YOLO, GovernanceDecision.DENY, False, False, GovernanceDecision.DENY),
        (PermissionMode.YOLO, GovernanceDecision.SANDBOX, False, False, GovernanceDecision.SANDBOX),
        (PermissionMode.EDIT, GovernanceDecision.ASK, False, True, GovernanceDecision.ALLOW),
        (PermissionMode.EDIT, GovernanceDecision.ASK, False, False, GovernanceDecision.ASK),
        (PermissionMode.EDIT, GovernanceDecision.DENY, False, True, GovernanceDecision.DENY),
        (PermissionMode.PLAN, GovernanceDecision.ALLOW, True, False, GovernanceDecision.ALLOW),
        (PermissionMode.PLAN, GovernanceDecision.ALLOW, False, False, GovernanceDecision.ASK),
        (PermissionMode.PLAN, GovernanceDecision.DENY, False, False, GovernanceDecision.DENY),
        (PermissionMode.PLAN, GovernanceDecision.SANDBOX, False, False, GovernanceDecision.SANDBOX),
        (PermissionMode.GUARDED, GovernanceDecision.ALLOW, False, False, GovernanceDecision.ALLOW),
        (PermissionMode.GUARDED, GovernanceDecision.ASK, False, False, GovernanceDecision.ASK),
    ],
)
def test_applyPermissionModeMatrix(mode, base, isReadOnly, isFileEditTool, expected):
    assert (
        applyPermissionMode(mode, base, isReadOnly=isReadOnly, isFileEditTool=isFileEditTool)
        is expected
    )


# ---------------------------------------------------------------------------
# 类型/动作合法性（R0 fail-closed，不猜）
# ---------------------------------------------------------------------------

def test_toolCallMustUseApplyPermissionModeEntry():
    with pytest.raises(AccessPolicyError):
        decideAccess(
            action=AccessAction.TOOL_CALL,
            principal=principal(),
            resource=knowledge(),
            context=context(),
        )


def test_actionResourceMismatchRaises():
    with pytest.raises(AccessPolicyError):
        decideAccess(
            action=AccessAction.USE_AGENT,
            principal=principal(),
            resource=knowledge(),
            context=context(),
        )
    with pytest.raises(AccessPolicyError):
        decideAccess(
            action=AccessAction.VIEW_KNOWLEDGE,
            principal=principal(),
            resource=AgentResource(tenantId="default", agentId="a1", ownerUserId="1"),
            context=context(),
        )


def test_emptyTenantsRaise():
    with pytest.raises(AccessPolicyError):
        decideAccess(
            action=AccessAction.VIEW_KNOWLEDGE,
            principal=principal(tenantId=""),
            resource=knowledge(),
            context=context(),
        )
    with pytest.raises(AccessPolicyError):
        decideAccess(
            action=AccessAction.VIEW_KNOWLEDGE,
            principal=principal(),
            resource=knowledge(tenantId=" "),
            context=context(),
        )