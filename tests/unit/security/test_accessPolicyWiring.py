# -*- coding: utf-8 -*-
"""Batch 1 策略接线守卫（specs/2026-12-31 §5/§7 Batch 1）。

红灯判据：以下调用点在委托前均不经过 `security.access_policy.decideAccess`：
- `security/principal_resolver.py` 尚不存在；
- `knowledge/repository.py` 五方法 + visible_items 各自手写判据；
- `knowledge/access_scope.py` 的 categoryAllowed / resolveReadAgent 各自判定；
- `api/agent_access.py`、`api/deps.py`、`api/endpoints/chat.py` 各自判定；
- `tool_layers/tool_governance.py` 仍按 PermissionMode 分支；
- `permission_mode.py` 纯裁决函数尚未迁到 access_policy；
- `api/auth.py` 的 APIKey 身份未挂 permissions、用户/默认身份缺 auth_source。

本文件既做 AST/源码守卫（判据不再复制），也做真实调用路径的行为对照
（旧判据允许/拒绝集合与 403 文案逐字不变）。
"""

from __future__ import annotations

import ast
import asyncio
import inspect
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from neurova.core.ast_scan import parseSource


def _policySpy(monkeypatch):
    import neurova.security.access_policy as policy_mod

    calls = []
    original = policy_mod.decideAccess

    def spy(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(policy_mod, "decideAccess", spy)
    return calls


# ---------------------------------------------------------------------------
# 0. principal_resolver 纯映射 + 部门事实取数单源
# ---------------------------------------------------------------------------

def test_principalResolverMapsIdentityKindsAndFacts():
    from neurova.security.access_policy import PrincipalKind
    from neurova.security.principal_resolver import principalFromIdentity

    user = principalFromIdentity({
        "user_id": "1", "username": "alice", "role": "user",
        "tenant_id": "t1", "auth_source": "jwt",
    })
    assert user.kind is PrincipalKind.USER
    assert user.userId == "1" and user.username == "alice"
    assert user.role == "user" and user.tenantId == "t1"
    assert user.authSource == "jwt"

    service = principalFromIdentity({
        "user_id": "system", "username": "service", "role": "admin",
        "tenant_id": "default", "auth_source": "service_token",
    })
    assert service.kind is PrincipalKind.SERVICE
    assert service.role == "admin"

    key = principalFromIdentity({
        "user_id": "1", "username": "apikey:k", "role": "user",
        "tenant_id": "t1", "auth_source": "api_key",
        "agent_id": "agent-1", "permissions": ["read", "write"],
    })
    assert key.kind is PrincipalKind.API_KEY
    assert key.apiKeyPermissions == frozenset({"read", "write"})
    assert key.apiKeyBoundAgentId == "agent-1"

    anonymous = principalFromIdentity({
        "user_id": "default", "username": "default", "role": "user",
        "tenant_id": "default", "auth_source": "default",
    })
    assert anonymous.kind is PrincipalKind.ANONYMOUS

    # 手搓身份字典（无 auth_source）沿用既有 user 语义，不误判成匿名/密钥
    legacy = principalFromIdentity({"user_id": "u1", "role": "user"})
    assert legacy.kind is PrincipalKind.USER
    assert legacy.tenantId == "default"


def test_resolveAccessContextConvertsDepartmentFacts(monkeypatch):
    from neurova.security.access_policy import DepartmentFacts
    from neurova.security.principal_resolver import resolveAccessContext

    monkeypatch.setattr(
        "neurova.auth.user_group_model.resolveUserDepartment",
        lambda username, **kw: {
            "tenant_id": "dept_root", "group_id": "g1",
            "allowed_categories": ["rnd", "ops"], "restricted": True,
            "default_category": None,
        },
    )
    context = resolveAccessContext({
        "user_id": "u1", "username": "alice", "role": "user",
        "tenant_id": "dept_root",
    })
    assert context.department == DepartmentFacts(True, ("rnd", "ops"))

    monkeypatch.setattr(
        "neurova.auth.user_group_model.resolveUserDepartment",
        lambda username, **kw: {
            "tenant_id": "default", "group_id": "g1",
            "allowed_categories": ["rnd"], "restricted": False,
            "default_category": None,
        },
    )
    assert resolveAccessContext({"username": "bob"}) == resolveAccessContext({"username": "bob"})
    assert resolveAccessContext({"username": "bob"}).department is None
    assert resolveAccessContext({"user_id": "u1"}).department is None
    assert resolveAccessContext(None).department is None


# ---------------------------------------------------------------------------
# 1. 知识仓储五方法 + visible_items 同源
# ---------------------------------------------------------------------------

def test_repositoryPermissionDecisionsRouteThroughPolicy(tmp_path, monkeypatch):
    from neurova.knowledge.repository import KnowledgeRepository
    from neurova.security.access_policy import AccessAction

    calls = _policySpy(monkeypatch)
    repo = KnowledgeRepository(tmp_path)
    item = repo.create_knowledge(
        "a1", title="条目", content="正文", category="general",
        owner_user_id="1", tenant_id="default", visibility="private",
    )
    user = {"user_id": "1", "username": "alice", "role": "user", "tenant_id": "default"}
    monkeypatch.setattr(repo, "_reviewerCategories", lambda uid: {"general"})

    assert repo.can_view(user, item) is True
    assert repo.can_modify(user, item) is True
    assert repo.can_categorize(user, item) is True
    assert repo.canReview(user, item) is True
    assert repo._canViewPage(user, item) is True
    assert repo.visible_items(user, scope="all")

    actions = [c["action"] for c in calls]
    for expected in (
        AccessAction.VIEW_KNOWLEDGE,
        AccessAction.MODIFY_KNOWLEDGE,
        AccessAction.CATEGORIZE_KNOWLEDGE,
        AccessAction.REVIEW_KNOWLEDGE,
        AccessAction.READ_PAGE,
    ):
        assert expected in actions, "权限方法未经 decideAccess：缺 %s" % expected.value
    assert all(c["resource"].tenantId == "default" for c in calls)


def test_repositoryMethodsCarryNoLegacyPermissionBranches():
    from neurova.knowledge.repository import KnowledgeRepository

    for name in ("can_view", "can_modify", "can_categorize", "canReview", "_canViewPage"):
        source = inspect.getsource(getattr(KnowledgeRepository, name))
        assert "_knowledgeAccess(" in source or "decideAccess" in source, (
            "%s 未路由到统一策略入口" % name
        )
        for legacy in ("tenant_matches(", "_is_admin(", "deptScope"):
            assert legacy not in source, "%s 仍保留旧判据 %s" % (name, legacy)
    helper = inspect.getsource(KnowledgeRepository._knowledgeAccess)
    assert "decideAccess" in helper


def test_repositoryVisibleItemsUsesPolicyEligibility(tmp_path, monkeypatch):
    from neurova.knowledge.repository import KnowledgeRepository
    from neurova.security.access_policy import AccessAction

    calls = _policySpy(monkeypatch)
    repo = KnowledgeRepository(tmp_path)
    repo.create_knowledge(
        "a1", title="公开", content="a", visibility="public",
        owner_user_id="1", tenant_id="t1",
    )
    repo.create_knowledge(
        "a1", title="他租户", content="b", visibility="public",
        owner_user_id="9", tenant_id="t2",
    )
    user = {"user_id": "1", "username": "alice", "role": "user", "tenant_id": "t1"}
    items = repo.visible_items(user, scope="all")
    assert [i["title"] for i in items] == ["公开"]
    viewCalls = [c for c in calls if c["action"] is AccessAction.VIEW_KNOWLEDGE]
    assert len(viewCalls) == 2, "visible_items 应逐条由 decideAccess 裁决"
    assert all("resource" in c and hasattr(c["resource"], "tenantId") for c in viewCalls)


# ---------------------------------------------------------------------------
# 2. access_scope 判定委托
# ---------------------------------------------------------------------------

def test_accessScopeCategoryAllowedRoutesThroughPolicy(monkeypatch):
    from neurova.knowledge import access_scope
    from neurova.security.access_policy import AccessAction

    calls = _policySpy(monkeypatch)
    assert access_scope.categoryAllowed("rnd", ["rnd"]) is True
    assert access_scope.categoryAllowed("other", ["rnd"]) is False
    assert access_scope.categoryAllowed("other", []) is False
    assert access_scope.categoryAllowed("other", None) is True
    actions = [c["action"] for c in calls]
    assert actions == [AccessAction.READ_KNOWLEDGE_FACT] * 4


def test_accessScopeResolveReadAgentRoutesThroughPolicy(monkeypatch):
    from neurova.knowledge import access_scope
    from neurova.security.access_policy import AccessAction

    calls = _policySpy(monkeypatch)
    monkeypatch.setattr(
        "neurova.api.agent_access.agentOwnerById",
        lambda agent_id: "u_bob" if agent_id == "other" else "u_alice",
    )
    user = {"user_id": "u_alice", "username": "alice", "role": "user", "tenant_id": "default"}
    assert access_scope.resolveReadAgent(user, "mine") == "mine"
    with pytest.raises(PermissionError, match="无权访问 Agent『other』（仅属主或管理员可操作）"):
        access_scope.resolveReadAgent(user, "other")
    assert [c["action"] for c in calls] == [AccessAction.READ_AGENT] * 2


# ---------------------------------------------------------------------------
# 3. agent_access 判定委托（错误文案逐字不变）
# ---------------------------------------------------------------------------

def test_agentAccessFunctionsRouteThroughPolicy(monkeypatch):
    from neurova.api import agent_access
    from neurova.security.access_policy import AccessAction

    calls = _policySpy(monkeypatch)
    assert agent_access.can_access_agent("u1", "user", "u1") is True
    assert agent_access.can_access_agent("u1", "user", "u2") is False
    assert agent_access.can_access_agent("u1", "user", None) is False
    assert agent_access.can_access_agent("root", "admin", None) is True
    actions = [c["action"] for c in calls]
    assert actions == [AccessAction.READ_AGENT] * 4

    monkeypatch.setattr(agent_access, "agentOwnerById", lambda agent_id: "u2")
    with pytest.raises(HTTPException) as exc:
        agent_access.requireAgentOwner("a1", {"user_id": "u1", "role": "user"}, action="修改")
    assert exc.value.status_code == 403
    assert exc.value.detail == "无权修改智能体『a1』（仅属主或管理员可操作）"
    assert calls[-1]["action"] is AccessAction.USE_AGENT


# ---------------------------------------------------------------------------
# 4. 角色门委托（403 文案逐字不变）
# ---------------------------------------------------------------------------

def test_roleGateRoutesThroughPolicyAndKeepsMessage(monkeypatch):
    from neurova.api import deps
    from neurova.security.access_policy import AccessAction

    calls = _policySpy(monkeypatch)
    gate = deps.require_role("admin")
    deniedUser = {"user_id": "u1", "username": "alice", "role": "user", "tenant_id": "default"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(gate(user=deniedUser))
    assert exc.value.status_code == 403
    assert exc.value.detail == "Insufficient permissions. Required role: admin"
    adminUser = dict(deniedUser, role="admin")
    assert asyncio.run(gate(user=adminUser)) is adminUser
    assert [c["action"] for c in calls] == [AccessAction.CHECK_ROLE] * 2
    assert calls[0]["resource"].requiredRole == "admin"


# ---------------------------------------------------------------------------
# 5. chat 部门门与分类白名单同源
# ---------------------------------------------------------------------------

def test_chatDeptGateRoutesThroughPolicyAndKeepsText(monkeypatch):
    from neurova.api.endpoints import chat
    from neurova.security.access_policy import AccessAction

    calls = _policySpy(monkeypatch)
    monkeypatch.setattr(
        "neurova.api.agent_access.agentDeptRootById",
        lambda agent_id: "dept_root" if agent_id == "bound" else None,
    )
    assert chat._deptGate("bound", {"role": "admin", "tenant_id": "other"}) is None
    assert chat._deptGate("free", {"role": "user", "tenant_id": "other"}) is None
    assert chat._deptGate("bound", {"role": "user", "tenant_id": "dept_root"}) is None
    denied = chat._deptGate("bound", {"role": "user", "tenant_id": "other_dept"})
    assert denied == "跨部门使用智能体被拒绝（说话人部门 ≠ 智能体部门 'dept_root'）"
    assert [c["action"] for c in calls] == [AccessAction.USE_AGENT] * 3


def test_chatSpeakerCategoriesUsesResolverContext(monkeypatch):
    from neurova.api.endpoints import chat

    monkeypatch.setattr(
        "neurova.auth.user_group_model.resolveUserDepartment",
        lambda username, **kw: (
            {"restricted": True, "allowed_categories": ["rnd"], "tenant_id": "dept_root"}
            if username == "alice" else {"restricted": False, "allowed_categories": []}
        ),
    )
    assert chat._speakerAllowedCategories({"username": "alice", "tenant_id": "dept_root"}) == ["rnd"]
    assert chat._speakerAllowedCategories({"username": "bob", "tenant_id": "default"}) is None
    assert chat._speakerAllowedCategories({"user_id": "u1"}) is None
    source = inspect.getsource(chat._speakerAllowedCategories)
    assert "resolveAccessContext" in source
    assert "resolveUserDepartment" not in source


# ---------------------------------------------------------------------------
# 6. tool_governance 模式分支清空 + permission_mode 纯函数单源
# ---------------------------------------------------------------------------

def test_toolGovernanceHasNoPermissionModeBranches():
    import textwrap
    from neurova.tool_layers.tool_governance import ToolGovernanceMixin

    source = inspect.getsource(ToolGovernanceMixin._applyPermissionMode)
    assert "applyPermissionMode(" in source
    tree = parseSource(textwrap.dedent(source))
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            text = ast.unparse(node.test)
            assert not any(
                token in text
                for token in ("PermissionMode.YOLO", "PermissionMode.EDIT", "PermissionMode.PLAN")
            ), "权限模式分支仍留在 tool_governance: %s" % text


def test_permissionModePureHelpersReExportedFromPolicy():
    from neurova.security import access_policy, permission_mode

    for name in (
        "_STRICTNESS",
        "FILE_EDIT_TOOLS",
        "inheritPermissionMode",
        "applyOrgCeiling",
        "delegateMode",
        "approvalModeToPermission",
        "neuacpPermissionToPermission",
    ):
        assert hasattr(access_policy, name), "access_policy 缺纯裁决助手 %s" % name
        assert getattr(permission_mode, name) is getattr(access_policy, name)


# ---------------------------------------------------------------------------
# 7. 身份字典补齐 auth_source / APIKey permissions
# ---------------------------------------------------------------------------

def test_apiKeyIdentityAlwaysCarriesPermissions():
    from neurova.api import auth

    apiKey = SimpleNamespace(
        user_id="u1", name="k1", agent_id="a1", key_id="kid-1",
        tenant_id="t1", permissions=["read"],
    )
    identity = auth._apiKeyIdentity(apiKey)
    assert identity["permissions"] == ["read"]
    assert identity["auth_source"] == "api_key"
    assert identity["agent_id"] == "a1" and identity["tenant_id"] == "t1"


def test_userAndDefaultIdentitiesCarryAuthSource():
    from neurova.api import auth

    jwtIdentity = auth._user_identity({"sub": "u1", "username": "alice", "role": "user"})
    assert jwtIdentity["auth_source"] == "jwt"
    assert auth._DEFAULT_USER["auth_source"] == "default"


def test_ontologyMcpApiKeyIdentityUsesSingleBuilder():
    from neurova import mcp_ontology_server

    source = inspect.getsource(mcp_ontology_server._resolveIdentityFromHeaders)
    assert "_apiKeyIdentity" in source
    assert '"permissions"' not in source, "MCP 侧不得再手搓第二份 APIKey 身份字段"


def test_memoryProxyAuthorizationRoutesThroughPolicy(monkeypatch):
    from neurova.api.endpoints import memory_proxy_api
    from neurova.security.access_policy import AccessAction

    calls = _policySpy(monkeypatch)
    fakeAgent = SimpleNamespace(config=SimpleNamespace(owner_user_id="u1"))
    monkeypatch.setattr(memory_proxy_api, "getProxyAgent", lambda agent_id: fakeAgent)
    monkeypatch.setattr(memory_proxy_api, "agentOwnerById", lambda agent_id: "u1")

    def status(payload, caller):
        _agent, resp = memory_proxy_api._authorizeProxyCall(
            "a1", caller, "openai", "req-1"
        )
        if resp is not None:
            return resp.status_code, resp.body.decode("utf-8")
        return 200, ""

    owner = {"user_id": "u1", "role": "user", "tenant_id": "default", "auth_source": "jwt"}
    assert status(fakeAgent, owner)[0] == 200
    readKey = {
        "user_id": "u1", "role": "user", "tenant_id": "default",
        "auth_source": "api_key", "permissions": ["read"],
    }
    code, body = status(fakeAgent, readKey)
    assert code == 403 and "没有 write 权限" in body
    boundKey = {
        "user_id": "u1", "role": "user", "tenant_id": "default",
        "auth_source": "api_key", "permissions": ["write"], "agent_id": "other",
    }
    code, body = status(fakeAgent, boundKey)
    assert code == 403 and "未绑定到此 Agent" in body
    stranger = dict(owner, user_id="u2")
    code, body = status(fakeAgent, stranger)
    assert code == 403 and "无权访问该 Agent" in body
    assert any(c["action"] is AccessAction.USE_AGENT for c in calls)
