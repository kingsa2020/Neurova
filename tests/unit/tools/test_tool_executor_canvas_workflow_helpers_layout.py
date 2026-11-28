# -*- coding: utf-8 -*-
"""ToolExecutor 画布、工作流与构建补偿辅助层归属契约。"""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import neurova.tool_executor as public_tool_executor
from neurova.collaboration.canvas_ops import CanvasOpError, CanvasVersionConflict
from neurova.tool_executor import ToolExecutor
from neurova.tool_layers import canvas_tools, workflow_tools


PROJECT_ROOT = Path(__file__).resolve().parents[3]
CANVAS_METHODS = {
    "_canvas_session_id",
    "_canvas_error_result",
    "_canvas_call",
    "_is_canvas_error",
}
WORKFLOW_METHODS = {
    "_customNodeSummary",
    "_currentBuildSession",
    "_workflowBatchId",
    "_repairCommitAllowed",
    "_journalBatchId",
    "_journalCanvasUndo",
    "_journalCanvasCreated",
    "_journalNodeActivation",
    "_journalWorkflowUpdate",
}


def testCanvasHelpersAreOwnedByCanvasMixin():
    for methodName in CANVAS_METHODS:
        method = getattr(ToolExecutor, methodName)
        assert method.__module__ == canvas_tools.__name__, (
            f"{methodName} 仍由 {method.__module__} 提供，应归入画布工具族"
        )


def testWorkflowHelpersAreOwnedByWorkflowMixin():
    for methodName in WORKFLOW_METHODS:
        method = getattr(ToolExecutor, methodName)
        assert method.__module__ == workflow_tools.__name__, (
            f"{methodName} 仍由 {method.__module__} 提供，应归入工作流工具族"
        )


def testCanvasWriteMethodsAreOwnedByCanvasMixin():
    assert "_CANVAS_WRITE_METHODS" in canvas_tools.CanvasToolsMixin.__dict__
    assert "_CANVAS_WRITE_METHODS" not in ToolExecutor.__dict__


def testHelpersAreNotDuplicatedInImplementation():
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
    assignedNames = {
        target.id
        for node in executor.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert not (definedMethods & (CANVAS_METHODS | WORKFLOW_METHODS))
    assert "_CANVAS_WRITE_METHODS" not in assignedNames


def testFacadeKeepsExecutorIdentityAndPrivateHelpers():
    assert public_tool_executor.ToolExecutor is ToolExecutor
    assert ToolExecutor._canvas_call is canvas_tools.CanvasToolsMixin._canvas_call
    assert ToolExecutor._journalWorkflowUpdate is workflow_tools.WorkflowToolsMixin._journalWorkflowUpdate


def testCanvasCallHonorsPublicFacadeServicePatch(monkeypatch):
    class Service:
        async def read_canvas(self, **kwargs):
            return {"id": kwargs["canvas_id"], "version": 3}

    monkeypatch.setattr(public_tool_executor, "get_canvas_op_service", lambda: Service())
    executor = ToolExecutor.__new__(ToolExecutor)
    result = asyncio.run(executor._canvas_call("read_canvas", canvas_id="canvas-1"))
    assert result == {"id": "canvas-1", "version": 3}


def testCanvasCallHonorsImplementationServicePatch(monkeypatch):
    class Service:
        async def read_canvas(self, **kwargs):
            return {"id": kwargs["canvas_id"], "version": 4}

    monkeypatch.setattr(
        "neurova.tool_layers.tool_executor_impl.get_canvas_op_service",
        lambda: Service(),
    )
    executor = ToolExecutor.__new__(ToolExecutor)
    result = asyncio.run(executor._canvas_call("read_canvas", canvas_id="canvas-2"))
    assert result == {"id": "canvas-2", "version": 4}


def testCanvasCallPrefersPublicFacadeWhenBothPathsPatched(monkeypatch):
    class PublicService:
        async def read_canvas(self, **kwargs):
            return {"id": kwargs["canvas_id"], "version": 5}

    class ImplementationService:
        async def read_canvas(self, **kwargs):
            return {"id": kwargs["canvas_id"], "version": 6}

    monkeypatch.setattr(public_tool_executor, "get_canvas_op_service", PublicService)
    monkeypatch.setattr(
        "neurova.tool_layers.tool_executor_impl.get_canvas_op_service",
        ImplementationService,
    )
    executor = ToolExecutor.__new__(ToolExecutor)
    result = asyncio.run(executor._canvas_call("read_canvas", canvas_id="canvas-3"))
    assert result == {"id": "canvas-3", "version": 5}


def testCanvasErrorsKeepStableShape():
    conflict = ToolExecutor._canvas_error_result(
        CanvasVersionConflict("stale", current_version=7)
    )
    assert conflict["success"] is False
    assert conflict["code"] == "version_conflict"
    assert conflict["current_version"] == 7
    assert "canvas_read" in conflict["error"]
    assert ToolExecutor._canvas_error_result(CanvasOpError("bad", "bad_op")) == {
        "success": False,
        "code": "bad_op",
        "error": "bad",
    }
    assert ToolExecutor._canvas_error_result(RuntimeError("boom")) == {
        "success": False,
        "code": "canvas_error",
        "error": "boom",
    }


def testCanvasUndoJournalKeepsCompensationPayload(monkeypatch):
    import neurova.build_mode.batch_journal as batchJournal
    import neurova.collaboration.canvas_store as canvasStore

    calls = []
    monkeypatch.setattr(
        batchJournal,
        "recordCompensation",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    monkeypatch.setattr(
        canvasStore,
        "get_canvas_store",
        lambda: SimpleNamespace(
            get=lambda canvasId: {"nodes": [{"id": "n1"}], "edges": []}
        ),
    )
    executor = ToolExecutor.__new__(ToolExecutor)
    monkeypatch.setattr(executor, "_journalBatchId", lambda: "batch-1")
    monkeypatch.setattr(executor, "_agent_identity", lambda: ("user-1", "agent-1"))
    executor._journalCanvasUndo("canvas-1")
    assert calls == [
        (
            ("batch-1",),
            {
                "surface": "canvas",
                "action": "restore_canvas",
                "payload": {
                    "canvas_id": "canvas-1",
                    "nodes": [{"id": "n1"}],
                    "edges": [],
                },
                "actor": "user-1",
            },
        )
    ]


def testWorkflowBatchAndRepairCommitKeepSemantics(monkeypatch):
    monkeypatch.setattr("neurova.core.build_context.getCurrentBuildSessionId", lambda: None)
    executor = ToolExecutor.__new__(ToolExecutor)
    assert executor._workflowBatchId({"batch_id": " batch-2 "}) == ("batch-2", None)
    monkeypatch.setenv("NEUROVA_NODE_REPAIR_COMMIT", "1")
    assert executor._repairCommitAllowed() is True
    monkeypatch.delenv("NEUROVA_NODE_REPAIR_COMMIT")
    assert executor._repairCommitAllowed() is False


def testCustomNodeSummaryKeepsStableShape():
    node = SimpleNamespace(
        type="custom:echo",
        label="Echo",
        description="echo input",
        category="custom",
        tier="basic",
        status="active",
        batch_id="batch-1",
        env_requirements=None,
        version=2,
    )
    assert ToolExecutor._customNodeSummary(node) == {
        "type": "custom:echo",
        "label": "Echo",
        "description": "echo input",
        "category": "custom",
        "tier": "basic",
        "status": "active",
        "batch_id": "batch-1",
        "env_requirements": [],
        "version": 2,
    }
