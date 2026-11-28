# -*- coding: utf-8 -*-
"""ToolExecutor SSH 与会话进程辅助层归属契约。"""
import ast
from pathlib import Path
from types import SimpleNamespace

from neurova.tool_executor import ToolExecutor
from neurova.tool_layers import computer_tools, tool_park


PROJECT_ROOT = Path(__file__).resolve().parents[3]
SSH_METHODS = {
    "_sessionProcess",
    "_registerSessionTreeReaper",
    "_sshExecutionBudget",
    "_sshCompactResult",
    "_emitSshTerminalEvent",
    "_sshNotExecutedPayload",
    "_sshNotExecutedEnvelope",
    "_findSshRemoteEndpoint",
    "_registerSshRemoteEndpoint",
    "_sshExecViaFunnel",
    "_handleSshHostConfirmation",
    "_awaitSshHostConfirmation",
    "_await_ssh_credential",
}


def testSshHelpersAreOwnedByComputerMixin():
    for methodName in SSH_METHODS:
        method = getattr(ToolExecutor, methodName)
        assert method.__module__ == computer_tools.__name__, (
            f"{methodName} 仍由 {method.__module__} 提供，应归入计算机工具族"
        )


def testSshHelpersAreNotDuplicatedInImplementation():
    source = (PROJECT_ROOT / "neurova/tool_layers/tool_executor_impl.py").read_text(
        encoding="utf-8"
    )
    executor = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.ClassDef) and node.name == "ToolExecutor"
    )
    definedMethods = {
        node.name for node in executor.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert not (definedMethods & SSH_METHODS), (
        f"主实现仍重复定义 SSH 辅助: {sorted(definedMethods & SSH_METHODS)}"
    )


def testComputerMixinDoesNotReverseDependOnExecutor():
    tree = ast.parse((PROJECT_ROOT / "neurova/tool_layers/computer_tools.py").read_text(
        encoding="utf-8"
    ))
    assert not any(
        isinstance(node, ast.Name) and node.id == "ToolExecutor"
        for node in ast.walk(tree)
    )
    assert not any(
        isinstance(node, ast.Import)
        and any(alias.name in {"neurova.tool_executor", "neurova.tool_layers.tool_executor_impl"} for alias in node.names)
        for node in ast.walk(tree)
    )
    assert not any(
        isinstance(node, ast.ImportFrom)
        and node.module in {"neurova.tool_executor", "neurova.tool_layers.tool_executor_impl"}
        for node in ast.walk(tree)
    )


def testSshProcessReaperImportIsNotRetainedInImplementation():
    tree = ast.parse((PROJECT_ROOT / "neurova/tool_layers/tool_executor_impl.py").read_text(
        encoding="utf-8"
    ))
    importedNames = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert "reapToolProcessTree" not in importedNames, (
        "会话进程树清算已迁入 ComputerToolsMixin，主实现不应保留未使用导入"
    )


def testSshNotExecutedPayloadHonorsExecutorEnvelopeOverride(monkeypatch):
    captured = {}

    def fakeEnvelope(**kwargs):
        captured.update(kwargs)
        return {"overridden": True}

    monkeypatch.setattr(ToolExecutor, "_sshNotExecutedEnvelope", staticmethod(fakeEnvelope))
    error = SimpleNamespace(phase="hold_exhausted", retryable=True, executed=False)
    payload = ToolExecutor._sshNotExecutedPayload(error, "host-a", "uptime")
    assert payload == {"overridden": True}
    assert captured == {
        "phase": "hold_exhausted",
        "retryable": True,
        "executed": False,
        "error": str(error),
        "host": "host-a",
        "command": "uptime",
    }


def testSshBudgetKeepsParkAndExplicitTimeoutSemantics(monkeypatch):
    monkeypatch.setattr(tool_park, "toolParkEnabled", lambda: True)
    monkeypatch.setattr(tool_park, "parkMaxSeconds", lambda: 800.0)
    assert ToolExecutor._sshExecutionBudget({}) == 800.0
    assert ToolExecutor._sshExecutionBudget({"timeout": 120}) == 120.0
    assert ToolExecutor._sshExecutionBudget({"timeout": 900}) == 800.0
    monkeypatch.setattr(tool_park, "toolParkEnabled", lambda: False)
    assert ToolExecutor._sshExecutionBudget({}) == 60.0
    assert ToolExecutor._sshExecutionBudget({"timeout": 120}) == 120.0


def testSshEnvelopeAndCompactResultKeepStableShape():
    envelope = ToolExecutor._sshNotExecutedEnvelope(
        phase="hold_exhausted",
        retryable=True,
        executed=False,
        error="offline",
        host="host-a",
        command="uptime",
        holdAttempts=2,
        holdElapsedMs=30,
    )
    assert envelope == {
        "success": False,
        "error_code": "REMOTE_NOT_EXECUTED",
        "phase": "hold_exhausted",
        "retryable": True,
        "executed": False,
        "error": "offline",
        "command": "uptime",
        "host": "host-a",
        "holdAttempts": 2,
        "holdElapsedMs": 30,
    }
    assert ToolExecutor._sshCompactResult(
        {"returncode": 0, "stdout": "ok", "stderr": ""}, "host-a", "uptime"
    ) == {
        "success": True,
        "returncode": 0,
        "stdout": "ok",
        "stderr": "",
        "command": "uptime",
        "host": "host-a",
    }
    noHoldEnvelope = ToolExecutor._sshNotExecutedEnvelope(
        phase="hold_exhausted",
        retryable=True,
        executed=False,
        error="offline",
        host="host-a",
        command="uptime",
    )
    assert "holdAttempts" not in noHoldEnvelope
    assert "holdElapsedMs" not in noHoldEnvelope
