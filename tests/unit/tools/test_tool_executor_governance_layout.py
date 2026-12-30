# -*- coding: utf-8 -*-
"""ToolExecutor 治理/审批辅助层布局契约。"""
import ast
import importlib.util
from pathlib import Path

from neurova.tool_executor import ToolExecutor
from neurova.tool_layers import tool_executor_impl


PROJECT_ROOT = Path(__file__).resolve().parents[3]
GOVERNANCE_MODULE = "neurova.tool_layers.tool_governance"
GOVERNANCE_METHODS = {
    "_sessionCommandParams",
    "_metacog_gate_check",
    "_agent_identity",
    "_callerDepartment",
    "_check_skill_declaration",
    "_governance_precheck",
    "_awaitApprovalVerdict",
    "_dynamicInterventionCheck",
    "_final_dispatch_recheck",
    "_findApprovedApproval",
    "_finalRecheckIntrinsic",
    "_sshHostKnownInBucket",
    "_execHeadWhitelisted",
    "_pathWithinSessionRoot",
    "_finalRecheckBounce",
    "_governance_fail_closed",
    "_approvalRoutingAddress",
    "_applyPermissionMode",
    "_verdictWithDecision",
    "_toolIsReadonly",
    "_create_approval_request",
    "_create_sandbox_escalation_request",
    "_audit_governance",
    "_buildGateGuard",
    "_gateRefusalRoute",
    "_gate_refusal",
    "_sandbox_scope",
    "_desktop_runtime_gate",
    "_profile_grant_gate",
    "_inject_browser_identity",
    "_strongIsolationSandbox",
    "_get_approval_manager",
}
GOVERNANCE_CONSTANTS = {
    "_SESSION_SHELL_TOOLS",
    "_FINAL_RECHECK_FILE_TOOLS",
    "_FINAL_RECHECK_EXEC_TOOLS",
    "_FINAL_RECHECK_SSH_TOOLS",
    "_GOVERNANCE_FAILOPEN_READONLY_TOOLS",
    "_BUILD_GATED_TOOLS",
}


def _governanceModule():
    assert importlib.util.find_spec(GOVERNANCE_MODULE) is not None, "缺少治理工具族模块"
    return importlib.import_module(GOVERNANCE_MODULE)


def testGovernanceMixinOwnsMethodsAndConstants():
    module = _governanceModule()
    mixin = module.ToolGovernanceMixin
    assert mixin in ToolExecutor.__mro__
    for methodName in GOVERNANCE_METHODS:
        method = getattr(ToolExecutor, methodName)
        assert method.__module__ == GOVERNANCE_MODULE, (
            f"{methodName} 仍由 {method.__module__} 提供，应迁入 {GOVERNANCE_MODULE}"
        )
    for constantName in GOVERNANCE_CONSTANTS:
        assert getattr(ToolExecutor, constantName) is getattr(mixin, constantName)


def testGovernanceMethodsAreNotDuplicatedInImplementation():
    source = (PROJECT_ROOT / "neurova/tool_layers/tool_executor_impl.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    executor = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ToolExecutor"
    )
    defined = {
        node.name for node in executor.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert not (defined & GOVERNANCE_METHODS), (
        f"主实现仍重复定义治理方法: {sorted(defined & GOVERNANCE_METHODS)}"
    )


def testLegacyApprovalManagerInjectionStillReachesMixin(monkeypatch):
    marker = object()
    monkeypatch.setattr(tool_executor_impl, "_get_approval_manager", lambda: marker)
    executor = ToolExecutor.__new__(ToolExecutor)
    assert executor._get_approval_manager() is marker


def testGovernanceAuditUsesSharedAuditLoggerSingleton(monkeypatch):
    from unittest.mock import MagicMock

    executor = ToolExecutor.__new__(ToolExecutor)
    executor._agent = None
    executor._agent_identity = lambda: ("u1", "default")
    fake_logger = MagicMock()
    monkeypatch.setattr(
        "neurova.security.audit_logger.get_audit_logger",
        lambda *args, **kwargs: fake_logger,
    )

    executor._audit_governance("demo_tool", {"decision": "deny"}, {"x": 1})

    fake_logger.log.assert_called_once()
    entry = fake_logger.log.call_args[0][0]
    assert entry.action == "governance:deny"
