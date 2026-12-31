# -*- coding: utf-8 -*-
"""AccessPolicy 纯函数守卫（specs/2026-12-31 §6.1，Batch 0）。"""

from __future__ import annotations

import ast
from pathlib import Path

from neurova.core.ast_scan import parseSource
from neurova.security.access_policy import (
    AccessAction,
    AccessContext,
    KnowledgeResource,
    PrincipalFacts,
    PrincipalKind,
    decideAccess,
)
from neurova.security.decision import GovernanceDecision, PermissionMode

REPO = Path(__file__).resolve().parents[3]
POLICY_FILES = (
    REPO / "neurova" / "security" / "access_policy.py",
    REPO / "neurova" / "security" / "decision.py",
)

# 纯函数只允许：标准库纯模块 + 自身决策枚举叶子 + 纯常量分享段模块
ALLOWED_IMPORT_PREFIXES = (
    "__future__",
    "enum",
    "dataclasses",
    "typing",
    "collections",
    "functools",
    "itertools",
    "neurova.knowledge.share_segment",
    "neurova.security.decision",
)


def _importedModules(tree: ast.AST) -> list:
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.append(node.module or "")
    return modules


def test_policyModulesImportOnlyPureAllowlist():
    for path in POLICY_FILES:
        code = path.read_text(encoding="utf-8")
        tree = parseSource(code)
        for module in _importedModules(tree):
            assert any(
                module == prefix or module.startswith(prefix + ".")
                for prefix in ALLOWED_IMPORT_PREFIXES
            ), "纯函数模块 %s 引入非白名单模块 %s" % (path.name, module)


def test_policyModulesHaveNoIoOrDynamicExecutionCalls():
    bannedCalls = {"open", "eval", "exec", "compile", "__import__"}
    for path in POLICY_FILES:
        tree = parseSource(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None) or ""
                assert name not in bannedCalls, "%s 调用了 %s" % (path.name, name)


def test_decisionEnumsAreSingleSourceReExports():
    from neurova.security.governance import GovernanceDecision as GovernanceReExport
    from neurova.security.permission_mode import PermissionMode as PermissionModeReExport

    assert GovernanceReExport is GovernanceDecision
    assert PermissionModeReExport is PermissionMode
    for path in (
        REPO / "neurova" / "security" / "governance.py",
        REPO / "neurova" / "security" / "permission_mode.py",
    ):
        tree = parseSource(path.read_text(encoding="utf-8"))
        classNames = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef)
        }
        assert "GovernanceDecision" not in classNames or path.name == "decision.py"
        assert "PermissionMode" not in classNames or path.name == "decision.py"


def test_decideAccessIsDeterministic():
    principal = PrincipalFacts(
        kind=PrincipalKind.USER,
        userId="1",
        username="alice",
        role="user",
        tenantId="default",
    )
    resource = KnowledgeResource(
        tenantId="default",
        category="general",
        visibility="private",
        ownerUserId="1",
    )
    first = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal,
        resource=resource,
        context=AccessContext(),
    )
    second = decideAccess(
        action=AccessAction.VIEW_KNOWLEDGE,
        principal=principal,
        resource=resource,
        context=AccessContext(),
    )
    assert first == second
    assert first.decision is GovernanceDecision.ALLOW