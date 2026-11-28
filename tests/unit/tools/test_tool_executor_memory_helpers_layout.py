# -*- coding: utf-8 -*-
"""ToolExecutor 召回与元认知辅助层归属契约。"""
import ast
import uuid
from pathlib import Path

import neurova.tool_executor as executorModule
from neurova.tool_executor import (
    FOLD_TIMING_BLOCK_MAX_CHARS,
    FOLD_TIMING_LESSON_SCAN_LIMIT,
    FOLD_TIMING_TEXT_BOUND,
    ToolExecutor,
)
from neurova.tool_layers import memory_tools


PROJECT_ROOT = Path(__file__).resolve().parents[3]
MEMORY_METHODS = {
    "_get_recall_guard",
    "_recall_by_call_id",
    "_recallSessionTranscript",
    "_compressRecallGuide",
    "_foldTimingBlock",
    "_metacognitionBlock",
    "_get_fallback_memory_manager",
}
MEMORY_STATE = {
    "_recall_guards",
    "_recall_guards_lock",
    "_COMPRESS_RECALL_PATHS",
    "_fallback_memory_manager",
    "_fallback_memory_manager_lock",
}
MEMORY_CONSTANTS = {
    "FOLD_TIMING_TEXT_BOUND": FOLD_TIMING_TEXT_BOUND,
    "FOLD_TIMING_LESSON_SCAN_LIMIT": FOLD_TIMING_LESSON_SCAN_LIMIT,
    "FOLD_TIMING_BLOCK_MAX_CHARS": FOLD_TIMING_BLOCK_MAX_CHARS,
}
EXPECTED_CONSTANTS = {
    "FOLD_TIMING_TEXT_BOUND": 96,
    "FOLD_TIMING_LESSON_SCAN_LIMIT": 100,
    "FOLD_TIMING_BLOCK_MAX_CHARS": 4000,
}


def testMemoryHelpersAreOwnedByMemoryMixin():
    for methodName in MEMORY_METHODS:
        method = getattr(ToolExecutor, methodName)
        assert method.__module__ == memory_tools.__name__, (
            f"{methodName} 仍由 {method.__module__} 提供，应归入记忆工具族"
        )


def _assertMemoryStateInherited():
    ownedState = {
        stateName: ToolExecutor.__dict__[stateName]
        for stateName in MEMORY_STATE
        if stateName in ToolExecutor.__dict__
    }
    for stateName in ownedState:
        delattr(ToolExecutor, stateName)
    try:
        for stateName in MEMORY_STATE:
            assert stateName in memory_tools.MemoryToolsMixin.__dict__, (
                f"MemoryToolsMixin 未持有状态 {stateName}"
            )
            assert getattr(ToolExecutor, stateName) is getattr(
                memory_tools.MemoryToolsMixin, stateName
            ), f"ToolExecutor 的 {stateName} 不是继承自记忆工具族"
    finally:
        for stateName, value in ownedState.items():
            setattr(ToolExecutor, stateName, value)


def testMemoryStateIsSingleOwnedAndInherited():
    _assertMemoryStateInherited()
    for constantName, expected in EXPECTED_CONSTANTS.items():
        assert MEMORY_CONSTANTS[constantName] == expected
        assert getattr(memory_tools, constantName) == expected
        assert getattr(executorModule, constantName) == expected


def testMemoryStateContractSurvivesExecutorWriteBack(monkeypatch):
    monkeypatch.setattr(ToolExecutor, "_fallback_memory_manager", object())
    _assertMemoryStateInherited()


def testMemoryHelpersAndStateAreNotDuplicatedInImplementation():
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
    assignedState = {
        target.id
        for node in executor.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    assert not (definedMethods & MEMORY_METHODS), (
        f"主实现仍重复定义召回辅助: {sorted(definedMethods & MEMORY_METHODS)}"
    )
    assert not (assignedState & MEMORY_STATE), (
        f"主实现仍重复持有召回状态: {sorted(assignedState & MEMORY_STATE)}"
    )


def testMemoryMixinDoesNotReverseDependOnExecutorClass():
    tree = ast.parse((PROJECT_ROOT / "neurova/tool_layers/memory_tools.py").read_text(
        encoding="utf-8"
    ))
    assert not any(
        isinstance(node, ast.Name) and node.id == "ToolExecutor"
        for node in ast.walk(tree)
    ), "MemoryToolsMixin 不得反向引用主实现 ToolExecutor"


def testRecallGuardRemainsSessionScopedThroughPublicClass():
    sessionId = f"layout-{uuid.uuid4().hex}"
    otherSessionId = f"layout-{uuid.uuid4().hex}"
    try:
        guard = ToolExecutor._get_recall_guard(sessionId)
        assert ToolExecutor._get_recall_guard(sessionId) is guard
        assert ToolExecutor._get_recall_guard(otherSessionId) is not guard
    finally:
        ToolExecutor._recall_guards.pop(sessionId, None)
        ToolExecutor._recall_guards.pop(otherSessionId, None)


def testCompressRecallGuideKeepsExecutablePaths():
    receipt = {
        "folded_ref": {
            "covers_ref": "fold:2@session",
            "turn_range": [3, 4],
            "covered_count": 2,
            "hash_samples": ["abc"],
        }
    }
    guide = ToolExecutor._compressRecallGuide(receipt)
    assert guide == {
        "covers_ref": "fold:2@session",
        "turn_range": [3, 4],
        "covered_count": 2,
        "hash_samples": ["abc"],
        "paths": list(ToolExecutor._COMPRESS_RECALL_PATHS),
    }
    assert len(guide["paths"]) == 3


def testCompressRecallGuideHonorsExecutorConstantOverride(monkeypatch):
    monkeypatch.setattr(ToolExecutor, "_COMPRESS_RECALL_PATHS", ("override-path",))
    guide = ToolExecutor._compressRecallGuide({
        "folded_ref": {"covers_ref": "fold:2@session"}
    })
    assert guide["paths"] == ["override-path"]
