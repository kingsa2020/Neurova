# -*- coding: utf-8 -*-
"""ToolExecutor 桌面观测与事件辅助层归属契约。"""
import ast
from pathlib import Path

import neurova.tool_executor as executorModule
from neurova.tool_executor import (
    ACTION_REFRESH_DELAY_SECONDS,
    COMPUTER_USE_TOOLS,
    ToolExecutor,
    computerActionRefreshTools,
    describe_computer_action,
    normalize_computer_params,
)
from neurova.tool_layers import computer_tools


PROJECT_ROOT = Path(__file__).resolve().parents[3]
COMPUTER_METHODS = {
    "_record_desktop_audit",
    "_desktop_uia",
    "_pixel_action_result",
    "_checkDesktopFrame",
    "_invalidateDesktopFrame",
    "_acquireForegroundLease",
    "_releaseForegroundLease",
    "_ensureSomMarkStore",
    "_somSessionKey",
    "_rememberSomMarks",
    "_recallSomMarks",
    "_normalize_browser_result",
    "_emit_computer_event",
    "_emit_action_refreshed_screenshot",
}
COMPUTER_FUNCTIONS = {
    "computerActionRefreshTools",
    "normalize_computer_params",
    "describe_computer_action",
}
COMPUTER_MODULE_STATE = {
    "COMPUTER_USE_TOOLS",
    "_PERCEPTION_SNAPSHOT_TOOLS",
    "ACTION_REFRESH_DELAY_SECONDS",
    "_foregroundLeaseLock",
    "_foregroundLease",
    "_COMPUTER_TOOL_PARAM_KEYS",
    "_BUTTON_ALIASES",
    "_INT_KEYS",
    "_FLOAT_KEYS",
}


def testDesktopHelpersAreOwnedByComputerMixin():
    for methodName in COMPUTER_METHODS:
        method = getattr(ToolExecutor, methodName)
        assert method.__module__ == computer_tools.__name__, (
            f"{methodName} 仍由 {method.__module__} 提供，应归入计算机工具族"
        )
    assert "_SOM_MARK_SESSIONS_KEPT" in computer_tools.ComputerToolsMixin.__dict__
    assert ToolExecutor._SOM_MARK_SESSIONS_KEPT == 64


def testComputerModuleFunctionsAndStateAreSingleOwned():
    for functionName in COMPUTER_FUNCTIONS:
        assert hasattr(computer_tools, functionName), f"计算机工具族缺函数 {functionName}"
        function = getattr(computer_tools, functionName)
        assert function.__module__ == computer_tools.__name__
        assert getattr(executorModule, functionName) is function
    for stateName in COMPUTER_MODULE_STATE:
        assert hasattr(computer_tools, stateName), f"计算机工具族缺模块状态 {stateName}"
        assert getattr(executorModule, stateName) is getattr(computer_tools, stateName)
    assert COMPUTER_USE_TOOLS is computer_tools.COMPUTER_USE_TOOLS
    assert ACTION_REFRESH_DELAY_SECONDS == computer_tools.ACTION_REFRESH_DELAY_SECONDS
    assert computerActionRefreshTools is computer_tools.computerActionRefreshTools
    assert describe_computer_action is computer_tools.describe_computer_action
    assert normalize_computer_params is computer_tools.normalize_computer_params


def testDesktopHelpersAreNotDuplicatedInImplementation():
    source = (PROJECT_ROOT / "neurova/tool_layers/tool_executor_impl.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    executor = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ToolExecutor"
    )
    definedMethods = {
        node.name for node in executor.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assignedClassState = {
        target.id
        for node in executor.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    moduleFunctions = {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    moduleState = {
        target.id
        for node in tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    assert not (definedMethods & COMPUTER_METHODS)
    assert "_SOM_MARK_SESSIONS_KEPT" not in assignedClassState
    assert not (moduleFunctions & COMPUTER_FUNCTIONS)
    assert not (moduleState & COMPUTER_MODULE_STATE)


def testComputerMixinDoesNotReverseDependOnExecutorClass():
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


def testForegroundLeaseRemainsCrossSessionExclusive(monkeypatch):
    monkeypatch.setattr(computer_tools, "_foregroundLease", {"owner": None}, raising=False)
    inst = ToolExecutor.__new__(ToolExecutor)
    session = {"key": "session-a"}
    monkeypatch.setattr(inst, "_somSessionKey", lambda: session["key"])

    assert inst._acquireForegroundLease() == "session-a"
    assert inst._acquireForegroundLease() == "session-a"
    session["key"] = "session-b"
    assert inst._acquireForegroundLease() is None
    inst._releaseForegroundLease("session-a")
    assert inst._acquireForegroundLease() == "session-b"
    inst._releaseForegroundLease("session-b")
    assert computer_tools._foregroundLease["owner"] is None


def testSomMarksRemainSessionScoped(monkeypatch):
    inst = ToolExecutor.__new__(ToolExecutor)
    session = {"key": "session-a"}
    monkeypatch.setattr(inst, "_somSessionKey", lambda: session["key"])

    inst._rememberSomMarks({"1": (10, 20)})
    session["key"] = "session-b"
    assert inst._recallSomMarks() == {}
    session["key"] = "session-a"
    assert inst._recallSomMarks() == {"1": (10, 20)}


def testBrowserNormalizationKeepsImageTrace():
    result = ToolExecutor._normalize_browser_result({
        "success": True,
        "image_base64": "large-image",
        "url": "https://example.test",
    })
    assert result["success"] is True
    assert result["has_image"] is True
    assert result["url"] == "https://example.test"
    assert "image_base64" not in result
