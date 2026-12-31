# -*- coding: utf-8 -*-
"""Batch 2 权限词汇单源 + rbac 退役守卫（specs/2026-12-31 §4.4.5 / §7 Batch 2）。

红灯判据（现状）：
- 仓内存在两份 `class Permission(Enum)`（`auth/user_group_model.py` 与 `security/rbac.py`）；
- `neurova.security.rbac` 仍可 import；
- `neurova.security.permission_catalog` 不存在。
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
from pathlib import Path

import pytest

import neurova
from neurova.core.ast_scan import parseSource

REPO = Path(__file__).resolve().parents[3]
NEUROVA_DIR = Path(neurova.__file__).resolve().parent
CATALOG_PATH = NEUROVA_DIR / "security" / "permission_catalog.py"

USER_GROUP_VALUES = {
    "USER_READ": "user:read",
    "USER_WRITE": "user:write",
    "USER_DELETE": "user:delete",
    "USER_LIST": "user:list",
    "AGENT_READ": "agent:read",
    "AGENT_WRITE": "agent:write",
    "AGENT_DELETE": "agent:delete",
    "AGENT_CREATE": "agent:create",
    "AGENT_MANAGE": "agent:manage",
    "MEMORY_READ": "memory:read",
    "MEMORY_WRITE": "memory:write",
    "MEMORY_DELETE": "memory:delete",
    "TOOL_READ": "tool:read",
    "TOOL_WRITE": "tool:write",
    "TOOL_DELETE": "tool:delete",
    "TOOL_CREATE": "tool:create",
    "SYSTEM_ADMIN": "system:admin",
    "SYSTEM_CONFIG": "system:config",
    "SYSTEM_MONITOR": "system:monitor",
    "ANALYTICS_READ": "analytics:read",
    "ANALYTICS_WRITE": "analytics:write",
    "COLLAB_READ": "collaboration:read",
    "COLLAB_WRITE": "collaboration:write",
    "COLLAB_MANAGE": "collaboration:manage",
}

RBAC_ONLY_VALUES = {
    "SYSTEM_READ": "system:read",
    "SYSTEM_WRITE": "system:write",
    "ROLE_READ": "role:read",
    "ROLE_WRITE": "role:write",
    "ROLE_DELETE": "role:delete",
    "API_KEY_READ": "api_key:read",
    "API_KEY_WRITE": "api_key:write",
    "API_KEY_DELETE": "api_key:delete",
    "AUDIT_READ": "audit:read",
    "AUDIT_EXPORT": "audit:export",
    "CONFIG_READ": "config:read",
    "CONFIG_WRITE": "config:write",
    "SKILL_READ": "skill:read",
    "SKILL_WRITE": "skill:write",
    "SKILL_DELETE": "skill:delete",
    "WORKFLOW_READ": "workflow:read",
    "WORKFLOW_WRITE": "workflow:write",
    "WORKFLOW_DELETE": "workflow:delete",
    "CHANNEL_READ": "channel:read",
    "CHANNEL_WRITE": "channel:write",
    "CHANNEL_DELETE": "channel:delete",
    "COMPLIANCE_READ": "compliance:read",
    "COMPLIANCE_WRITE": "compliance:write",
}

SYSTEM_GROUP_GOLDENS = {
    "super_admin": list(USER_GROUP_VALUES.values()),
    "admin": [
        "user:read", "user:write", "user:list", "agent:read", "agent:write",
        "agent:create", "agent:manage", "memory:read", "memory:write",
        "tool:read", "tool:write", "tool:create", "system:config",
        "system:monitor", "analytics:read", "collaboration:read",
        "collaboration:write", "collaboration:manage",
    ],
    "developer": [
        "user:read", "agent:read", "agent:write", "agent:create",
        "memory:read", "memory:write", "tool:read", "tool:write",
        "tool:create", "system:monitor", "analytics:read",
        "collaboration:read", "collaboration:write",
    ],
    "user": [
        "user:read", "agent:read", "agent:write", "memory:read",
        "memory:write", "tool:read", "collaboration:read",
    ],
    "guest": ["user:read", "agent:read", "tool:read"],
}


def test_onlyOnePermissionEnumClassInProduction():
    hits = []
    for path in NEUROVA_DIR.rglob("*.py"):
        try:
            tree = parseSource(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "Permission":
                hits.append(path.relative_to(REPO).as_posix())
    assert hits == ["neurova/security/permission_catalog.py"], (
        "仓内必须只剩 permission_catalog 一份 Permission 枚举，实得 %s" % hits
    )


def test_rbacModuleCannotBeImported():
    assert importlib.util.find_spec("neurova.security.rbac") is None, (
        "neurova.security.rbac 已退役，不得再存在模块文件"
    )
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.security.rbac")


def test_permissionCatalogIsUnionDedupByValue():
    from neurova.security.permission_catalog import Permission

    expected = dict(USER_GROUP_VALUES)
    expected.update(RBAC_ONLY_VALUES)
    assert {p.name: p.value for p in Permission} == expected
    values = [p.value for p in Permission]
    assert len(values) == len(set(values)), "按 value 去重后不得有重复成员"
    assert Permission.USER_READ.value == "user:read"


def test_userGroupModelAndPackagesShareCatalogEnum():
    from neurova.auth import Permission as AuthPermission
    from neurova.auth import user_group_model
    from neurova.security import Permission as SecurityPermission
    from neurova.security.permission_catalog import Permission

    assert user_group_model.Permission is Permission
    assert AuthPermission is Permission
    assert SecurityPermission is Permission


def test_systemGroupSerializationGolden():
    from neurova.auth.user_group_model import (
        create_admin_group,
        create_developer_group,
        create_guest_group,
        create_super_admin_group,
        create_user_group,
    )

    builders = {
        "super_admin": create_super_admin_group,
        "admin": create_admin_group,
        "developer": create_developer_group,
        "user": create_user_group,
        "guest": create_guest_group,
    }
    for gid, builder in builders.items():
        group = builder()
        assert [p.value for p in group.permissions] == SYSTEM_GROUP_GOLDENS[gid]
        payload = group.to_dict()
        assert payload["permissions"] == SYSTEM_GROUP_GOLDENS[gid]
        # 往返 JSON 逐字保持
        roundtrip = json.loads(json.dumps(payload, ensure_ascii=False))
        rebuilt = type(group).from_dict(roundtrip)
        assert rebuilt.to_dict()["permissions"] == SYSTEM_GROUP_GOLDENS[gid]


def test_noProductionCodeReferencesRetiredRbac():
    offenders = []
    for path in NEUROVA_DIR.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "neurova.security.rbac" in text or "RBACManager" in text:
            offenders.append(path.relative_to(REPO).as_posix())
    assert offenders == [], "生产代码仍引用已退役 RBAC：%s" % offenders
