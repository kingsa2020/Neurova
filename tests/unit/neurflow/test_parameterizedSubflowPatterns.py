# -*- coding: utf-8 -*-
"""参数化流程模式/子流模板最小改造的红绿灯测试。

覆盖四条契约：
1. condition / loop break_condition 支持 `$input.x` / `$node.n.output.x` 点路径，
   且字符串参数不再被通用变量插值去引号改写；
2. start 输入 schema 在 executor / API / workflow_as_tool / subflow 同一份校验；
3. builtin:subflow 支持显式 output_mapping、必填/类型错误诚实失败、删除守卫识别真节点名；
4. 共享模式 + 三条退款 wrapper 实跑复用，改模式一处生效。
"""

from __future__ import annotations

import os
import tempfile
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest


@contextmanager
def _tempStorage():
    from neurova.collaboration.neurflow.storage import NeurflowStorage

    with tempfile.TemporaryDirectory() as d:
        storage = NeurflowStorage(os.path.join(d, "nf.db"))
        try:
            yield storage
        finally:
            storage.close()


def _wf(wid, nodes=None, edges=None, status="published", variables=None, metadata=None):
    from neurova.collaboration.neurflow.models import WorkflowDefinition, WorkflowStatus

    return WorkflowDefinition(
        id=wid,
        name=wid,
        description="",
        version="1.0.0",
        nodes=nodes or [],
        edges=edges or [],
        variables=variables or [],
        tags=[],
        category="test",
        author="test",
        created_at=time.time(),
        updated_at=time.time(),
        status=WorkflowStatus(status) if isinstance(status, str) else status,
        metadata=metadata or {},
    )


def _node(nid, ntype, config=None, label=None):
    from neurova.collaboration.neurflow.models import WorkflowNode

    return WorkflowNode(
        id=nid,
        type=ntype,
        position={"x": 0, "y": 0},
        config=config or {},
        label=label,
    )


def _edge(eid, source, target, source_handle=None, target_handle=None):
    from neurova.collaboration.neurflow.models import WorkflowEdge

    return WorkflowEdge(
        id=eid,
        source=source,
        target=target,
        source_handle=source_handle,
        target_handle=target_handle,
    )


def _requiredSchemaWorkflow(wid="wf_contract"):
    return _wf(
        wid,
        [
            _node(
                "start",
                "builtin:start",
                {
                    "inputs_schema": {
                        "kind": {"type": "textarea", "required": True},
                        "amount": {"type": "slider", "required": True},
                    }
                },
            ),
            _node("end", "builtin:end"),
        ],
        [_edge("e1", "start", "end")],
    )


def _branchWorkflow():
    return _wf(
        "wf_branch",
        [
            _node("start", "builtin:start"),
            _node("cond", "builtin:condition", {"expression": "$input.kind == 'shipped'"}),
            _node("a", "builtin:transform", {"expression": "shipped"}),
            _node("b", "builtin:transform", {"expression": "presale"}),
            _node("end", "builtin:end"),
        ],
        [
            _edge("e1", "start", "cond"),
            _edge("e2", "cond", "a", source_handle="true"),
            _edge("e3", "cond", "b", source_handle="false"),
            _edge("e4", "a", "end"),
            _edge("e5", "b", "end"),
        ],
    )


@pytest.mark.asyncio
async def testConditionStringInputParameterSelectsBranch():
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor

    executor = WorkflowExecutor()
    shipped = await executor.execute(_branchWorkflow(), inputs={"kind": "shipped"})
    assert shipped.status.value == "completed", shipped.error
    assert shipped.node_results["a"].status == "success"
    assert shipped.node_results["b"].status == "skipped"

    presale = await executor.execute(_branchWorkflow(), inputs={"kind": "presale"})
    assert presale.status.value == "completed", presale.error
    assert presale.node_results["a"].status == "skipped"
    assert presale.node_results["b"].status == "success"


def testSafeEvalSupportsDottedVariables():
    from neurova.collaboration.neurflow.safe_eval import safe_eval_condition

    context = {
        "$input": {"kind": "shipped", "count": 5},
        "$node": {"n1": {"output": {"score": 9, "label": "ok"}}},
    }
    assert safe_eval_condition("$input.kind == 'shipped'", context) is True
    assert safe_eval_condition("$node.n1.output.score >= 8", context) is True
    assert safe_eval_condition("$node.n1.output.label == 'ok'", context) is True
    assert safe_eval_condition("$input.count > 2", context) is True


@pytest.mark.asyncio
async def testLoopBreakConditionStringInputParameter():
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor

    wf = _wf(
        "wf_loop_contract",
        [
            _node("start", "builtin:start"),
            _node(
                "loop",
                "builtin:loop",
                {"max_iterations": 5, "break_condition": "$input.stop == 'yes'"},
            ),
            _node("body", "builtin:transform", {"expression": "iter"}),
            _node("end", "builtin:end"),
        ],
        [
            _edge("e1", "start", "loop"),
            _edge("e2", "loop", "body", source_handle="current"),
            _edge("e3", "body", "loop", target_handle="loop_body"),
            _edge("e4", "loop", "end", source_handle="loop_done"),
        ],
    )
    instance = await WorkflowExecutor().execute(wf, inputs={"stop": "yes"})
    assert instance.status.value == "completed", instance.error
    out = instance.node_results["loop"].output
    assert out["iterations"] == 1, out
    assert out["broken"] is True, out


def testCentralInputSchemaParserAndValidator():
    from neurova.collaboration.neurflow.validation import (
        startInputFields,
        validateWorkflowInputs,
    )

    wf = _requiredSchemaWorkflow()
    fields = startInputFields(wf)
    assert [f["name"] for f in fields] == ["kind", "amount"]
    assert [f["type"] for f in fields] == ["string", "number"]

    missing = validateWorkflowInputs(wf, {"amount": 10})
    assert missing and "kind" in missing

    wrong = validateWorkflowInputs(wf, {"kind": "shipped", "amount": "abc"})
    assert wrong and "amount" in wrong and "number" in wrong

    assert validateWorkflowInputs(wf, {"kind": "shipped", "amount": 10}) is None
    # fields 列表形态与 inputs_schema dict 形态同源
    fieldsWf = _wf(
        "wf_fields",
        [
            _node(
                "start",
                "builtin:start",
                {"fields": [{"name": "theme", "type": "string", "required": True}]},
            )
        ],
        [],
    )
    assert startInputFields(fieldsWf)[0]["name"] == "theme"
    assert validateWorkflowInputs(fieldsWf, {}) and "theme" in validateWorkflowInputs(fieldsWf, {})


@pytest.mark.asyncio
async def testExecutorRejectsMissingAndWrongTypeInputs():
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor

    missing = await WorkflowExecutor().execute(_requiredSchemaWorkflow(), inputs={})
    assert missing.status.value == "failed"
    assert "kind" in (missing.error or "")

    wrong = await WorkflowExecutor().execute(
        _requiredSchemaWorkflow(), inputs={"kind": "shipped", "amount": "not-a-number"}
    )
    assert wrong.status.value == "failed"
    assert "amount" in (wrong.error or "")


@pytest.mark.asyncio
async def testWorkflowAsToolRejectsWrongType():
    from neurova.collaboration.neurflow.storage import NeurflowStorage
    from neurova.collaboration.neurflow.workflow_as_tool import execute_workflow_as_tool

    with _tempStorage() as storage:
        storage.save_workflow(_requiredSchemaWorkflow("wf_tool_contract"))
        outcome = await execute_workflow_as_tool(
            "wf_tool_contract",
            {"kind": "shipped", "amount": "bad"},
            storage=storage,
        )
    assert outcome["success"] is False
    assert "amount" in (outcome.get("error") or "")


def testApiExecuteRejectsMissingRequiredInput():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.auth import get_current_user, get_current_user_or_default
    from neurova.api.endpoints import neurflow_api as nf
    from neurova.collaboration.neurflow.models import ExecutionInstance, WorkflowStatus
    with _tempStorage() as storage:
        storage.save_workflow(_requiredSchemaWorkflow("wf_api_contract"), user_id="u1")

        app = FastAPI()
        app.include_router(nf.router, prefix="/api/v1/neurflow")
        app.dependency_overrides[get_current_user] = lambda: {
            "user_id": "u1", "role": "user", "username": "u1"
        }
        app.dependency_overrides[get_current_user_or_default] = lambda: {
            "user_id": "u1", "role": "user", "username": "u1"
        }
        client = TestClient(app)
        fake_agent = SimpleNamespace(
            memory_manager=SimpleNamespace(_emotion_module=object()),
            context_orchestrator=SimpleNamespace(context_pool=object()),
            crystallizer=object(),
        )
        fake_executor = SimpleNamespace(
            execute=AsyncMock(
                return_value=ExecutionInstance(
                    id="exec_api_1",
                    workflow_id="wf_api_contract",
                    status=WorkflowStatus.COMPLETED,
                    inputs={},
                    outputs={},
                )
            )
        )
        with patch.object(nf, "_get_storage", lambda: storage), \
             patch.object(nf, "get_agent_instance", lambda aid: fake_agent), \
             patch.object(nf, "get_workflow_executor", lambda: fake_executor):
            resp = client.post(
                "/api/v1/neurflow/workflows/wf_api_contract/execute",
                json={"inputs": {}},
            )
        assert resp.status_code == 400, resp.text
        assert "kind" in str(resp.json().get("detail"))


@pytest.mark.asyncio
async def testSubflowContractRejectsMissingAndWrongType():
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor

    pattern = _requiredSchemaWorkflow("wf_pattern_contract")
    wrapper = _wf(
        "wf_wrapper_contract",
        [
            _node("start", "builtin:start"),
            _node(
                "sub",
                "builtin:subflow",
                {"workflow_id": "wf_pattern_contract", "input_mapping": {"kind": "$input.kind"}},
            ),
            _node("end", "builtin:end"),
        ],
        [
            _edge("e1", "start", "sub"),
            _edge("e2", "sub", "end"),
        ],
    )
    loader = lambda ref: pattern if ref == "wf_pattern_contract" else None
    executor = WorkflowExecutor()
    missing = await executor.execute(wrapper, inputs={"kind": "shipped"}, subflow_loader=loader)
    assert missing.status.value == "failed"
    assert "amount" in (missing.error or "")

    wrapperWrong = _wf(
        "wf_wrapper_wrong",
        [
            _node("start", "builtin:start"),
            _node(
                "sub",
                "builtin:subflow",
                {
                    "workflow_id": "wf_pattern_contract",
                    "input_mapping": {"kind": "shipped", "amount": "bad"},
                },
            ),
            _node("end", "builtin:end"),
        ],
        [_edge("e1", "start", "sub"), _edge("e2", "sub", "end")],
    )
    wrong = await executor.execute(wrapperWrong, inputs={}, subflow_loader=loader)
    assert wrong.status.value == "failed"
    assert "amount" in (wrong.error or "")


@pytest.mark.asyncio
async def testSubflowOutputMappingExposesNamedOutputs():
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor

    pattern = _wf(
        "wf_pattern_output",
        [
            _node(
                "start",
                "builtin:start",
                {"inputs_schema": {"topic": {"type": "input", "required": True}}},
            ),
            _node("v", "builtin:variable", {"name": "x", "value": "$input.topic"}),
            _node("end", "builtin:end", {"output_mapping": {"echo": "$node.v.output.value"}}),
        ],
        [_edge("e1", "start", "v"), _edge("e2", "v", "end")],
    )
    wrapper = _wf(
        "wf_wrapper_output",
        [
            _node("start", "builtin:start"),
            _node(
                "sub",
                "builtin:subflow",
                {
                    "workflow_id": "wf_pattern_output",
                    "input_mapping": {"topic": "$input.topic"},
                    "output_mapping": {"reply": "$outputs.result.echo"},
                },
            ),
            _node("end", "builtin:end", {"output_mapping": {"reply": "$node.sub.output.reply"}}),
        ],
        [_edge("e1", "start", "sub"), _edge("e2", "sub", "end")],
    )
    loader = lambda ref: pattern if ref == "wf_pattern_output" else None
    instance = await WorkflowExecutor().execute(
        wrapper, inputs={"topic": "hello"}, subflow_loader=loader
    )
    assert instance.status.value == "completed", instance.error
    assert instance.outputs["result"]["reply"] == "hello"


@pytest.mark.asyncio
async def testThreeRefundWrappersShareOnePattern():
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor

    pattern = _wf(
        "wf_refund_pattern",
        [
            _node(
                "start",
                "builtin:start",
                {
                    "inputs_schema": {
                        "kind": {"type": "input", "required": True},
                        "amount": {"type": "slider", "required": True},
                    }
                },
            ),
            _node("cond", "builtin:condition", {"expression": "$input.kind == 'shipped'"}),
            _node("route_shipped", "builtin:variable", {"name": "route", "value": "auto"}),
            _node("route_other", "builtin:variable", {"name": "route", "value": "manual"}),
            _node("step_check", "builtin:transform", {"expression": "check"}),
            _node("step_calc", "builtin:transform", {"expression": "calc"}),
            _node("step_refund", "builtin:transform", {"expression": "refund"}),
            _node("step_notify", "builtin:transform", {"expression": "notify"}),
            _node(
                "end",
                "builtin:end",
                {
                    "output_mapping": {
                        "branch": "$node.cond.output.branch",
                        "amount": "$input.amount",
                    }
                },
            ),
        ],
        [
            _edge("e1", "start", "cond"),
            _edge("e2", "cond", "route_shipped", source_handle="true"),
            _edge("e3", "cond", "route_other", source_handle="false"),
            _edge("e4", "route_shipped", "step_check"),
            _edge("e5", "route_other", "step_check"),
            _edge("e6", "step_check", "step_calc"),
            _edge("e7", "step_calc", "step_refund"),
            _edge("e8", "step_refund", "step_notify"),
            _edge("e9", "step_notify", "end"),
        ],
    )
    patternSteps = [n for n in pattern.nodes if n.id.startswith("step_")]
    assert len(patternSteps) == 4

    loader = lambda ref: pattern if ref == "wf_refund_pattern" else None
    executor = WorkflowExecutor()
    scenarios = [
        ("wf_refund_sale", "shipped", 101),
        ("wf_refund_after", "presale", 202),
        ("wf_refund_presale", "other", 303),
    ]
    for wid, kind, amount in scenarios:
        wrapper = _wf(
            wid,
            [
                _node("start", "builtin:start"),
                _node(
                    "sub",
                    "builtin:subflow",
                    {
                        "workflow_id": "wf_refund_pattern",
                        "input_mapping": {"kind": kind, "amount": "$input.amount"},
                        "output_mapping": {
                            "branch": "$outputs.result.branch",
                            "amount": "$outputs.result.amount",
                        },
                    },
                ),
                _node(
                    "end",
                    "builtin:end",
                    {"output_mapping": {"branch": "$node.sub.output.branch", "amount": "$node.sub.output.amount"}},
                ),
            ],
            [_edge("e1", "start", "sub"), _edge("e2", "sub", "end")],
        )
        instance = await executor.execute(wrapper, inputs={"amount": amount}, subflow_loader=loader)
        assert instance.status.value == "completed", (wid, instance.error)
        assert instance.outputs["result"] == {
            "branch": "true" if kind == "shipped" else "false",
            "amount": amount,
        }


@pytest.mark.asyncio
async def testPatternUpdatePropagatesToWrappers():
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor
    with _tempStorage() as storage:
        pattern = _wf(
            "wf_live_pattern",
            [
                _node("start", "builtin:start"),
                _node("v", "builtin:variable", {"name": "marker", "value": "v1"}),
                _node("end", "builtin:end", {"output_mapping": {"marker": "$node.v.output.value"}}),
            ],
            [_edge("e1", "start", "v"), _edge("e2", "v", "end")],
        )
        storage.save_workflow(pattern, user_id="u1")
        wrapper = _wf(
            "wf_live_wrapper",
            [
                _node("start", "builtin:start"),
                _node(
                    "sub",
                    "builtin:subflow",
                    {
                        "workflow_id": "wf_live_pattern",
                        "output_mapping": {"marker": "$outputs.result.marker"},
                    },
                ),
                _node("end", "builtin:end", {"output_mapping": {"marker": "$node.sub.output.marker"}}),
            ],
            [_edge("e1", "start", "sub"), _edge("e2", "sub", "end")],
        )
        storage.save_workflow(wrapper, user_id="u1")
        loader = lambda ref: storage.get_workflow(ref)
        executor = WorkflowExecutor()
        first = await executor.execute(wrapper, inputs={}, subflow_loader=loader)
        assert first.status.value == "completed", first.error
        assert first.outputs["result"]["marker"] == "v1"

        pattern.nodes[1].config["value"] = "v2"
        storage.save_workflow(pattern, user_id="u1")
        second = await executor.execute(wrapper, inputs={}, subflow_loader=loader)
        assert second.status.value == "completed", second.error
        assert second.outputs["result"]["marker"] == "v2"


def testFindSubflowReferencesRecognisesBuiltinNodeType():
    with _tempStorage() as storage:
        storage.save_workflow(_wf("wf_target"), user_id="u1")
        holder = _wf(
            "wf_holder",
            [
                _node("start", "builtin:start"),
                _node("sf", "builtin:subflow", {"workflow_id": "wf_target"}),
                _node("end", "builtin:end"),
            ],
            [_edge("e1", "start", "sf"), _edge("e2", "sf", "end")],
        )
        storage.save_workflow(holder, user_id="u1")
        assert "wf_holder" in storage.find_subflow_references("wf_target")

@pytest.mark.asyncio
async def testSubflowPatternSupportsParallelAndLoop():
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor

    pattern = _wf(
        "wf_ctl_pattern",
        [
            _node("start", "builtin:start"),
            _node("par", "builtin:parallel", {"branches_count": 2}),
            _node("a", "builtin:transform", {"expression": "A"}),
            _node("b", "builtin:transform", {"expression": "B"}),
            _node("merge", "builtin:merge", {"strategy": "all"}),
            _node("loop", "builtin:loop", {"max_iterations": 2}),
            _node("body", "builtin:transform", {"expression": "iter"}),
            _node(
                "end",
                "builtin:end",
                {
                    "output_mapping": {
                        "loop_iters": "$node.loop.output.iterations",
                        "par_branches": "$node.par.output.branches_count",
                    }
                },
            ),
        ],
        [
            _edge("e1", "start", "par"),
            _edge("e2", "par", "a"),
            _edge("e3", "par", "b"),
            _edge("e4", "a", "merge"),
            _edge("e5", "b", "merge"),
            _edge("e6", "merge", "loop"),
            _edge("e7", "loop", "body", source_handle="current"),
            _edge("e8", "body", "loop", target_handle="loop_body"),
            _edge("e9", "loop", "end", source_handle="loop_done"),
        ],
    )
    wrapper = _wf(
        "wf_ctl_wrapper",
        [
            _node("start", "builtin:start"),
            _node(
                "sub",
                "builtin:subflow",
                {
                    "workflow_id": "wf_ctl_pattern",
                    "output_mapping": {
                        "loop_iters": "$outputs.result.loop_iters",
                        "par_branches": "$outputs.result.par_branches",
                    },
                },
            ),
            _node(
                "end",
                "builtin:end",
                {
                    "output_mapping": {
                        "loop_iters": "$node.sub.output.loop_iters",
                        "par_branches": "$node.sub.output.par_branches",
                    }
                },
            ),
        ],
        [_edge("e1", "start", "sub"), _edge("e2", "sub", "end")],
    )
    loader = lambda ref: pattern if ref == "wf_ctl_pattern" else None
    instance = await WorkflowExecutor().execute(wrapper, {}, subflow_loader=loader)
    assert instance.status.value == "completed", instance.error
    assert instance.outputs["result"] == {"loop_iters": 2, "par_branches": 2}


def testTemplateVisibilityGate():
    with _tempStorage() as storage:
        from neurova.collaboration.neurflow.models import WorkflowDefinition, WorkflowNode

        def _template(wid, owner, public=False, template=True):
            wf = _wf(
                wid,
                [_node("start", "builtin:start"), _node("end", "builtin:end")],
                [_edge("e1", "start", "end")],
            )
            wf.template = template
            wf.public = public
            storage.save_workflow(wf, user_id=owner)

        _template("tmpl_alice", "alice", public=False)
        _template("tmpl_bob", "bob", public=False)
        _template("tmpl_public", "alice", public=True)
        alice = {t.id for t in storage.list_templates(requester_id="alice")}
        bob = {t.id for t in storage.list_templates(requester_id="bob")}
        allTemplates = {t.id for t in storage.list_templates()}
        assert "tmpl_alice" in alice and "tmpl_public" in alice and "tmpl_bob" not in alice
        assert "tmpl_bob" in bob and "tmpl_public" in bob and "tmpl_alice" not in bob
        assert {"tmpl_alice", "tmpl_bob", "tmpl_public"} <= allTemplates


def testApiTemplateInstantiateHonoursVisibility():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.auth import get_current_user, get_current_user_or_default
    from neurova.api.endpoints import neurflow_api as nf

    with _tempStorage() as storage:
        aliceTemplate = _wf(
            "tmpl_private_alice",
            [_node("start", "builtin:start"), _node("end", "builtin:end")],
            [_edge("e1", "start", "end")],
        )
        aliceTemplate.template = True
        storage.save_workflow(aliceTemplate, user_id="alice")
        publicTemplate = _wf(
            "tmpl_public_api",
            [_node("start", "builtin:start"), _node("end", "builtin:end")],
            [_edge("e1", "start", "end")],
        )
        publicTemplate.template = True
        publicTemplate.public = True
        storage.save_workflow(publicTemplate, user_id="alice")

        app = FastAPI()
        app.include_router(nf.router, prefix="/api/v1/neurflow")
        app.dependency_overrides[get_current_user] = lambda: {
            "user_id": "bob", "role": "user", "username": "bob"
        }
        app.dependency_overrides[get_current_user_or_default] = lambda: {
            "user_id": "bob", "role": "user", "username": "bob"
        }
        client = TestClient(app)
        with patch.object(nf, "_get_storage", lambda: storage),              patch.object(nf, "_requester_project_ids", lambda uid: set()):
            listed = client.get("/api/v1/neurflow/templates")
            assert listed.status_code == 200
            ids = {t["id"] for t in listed.json()["templates"]}
            assert "tmpl_public_api" in ids
            assert "tmpl_private_alice" not in ids
            private = client.post("/api/v1/neurflow/templates/tmpl_private_alice/instantiate", json={})
            assert private.status_code == 404
            public = client.post("/api/v1/neurflow/templates/tmpl_public_api/instantiate", json={})
            assert public.status_code == 201

@pytest.mark.asyncio
async def testSubflowVersionPinLoadsHistoricalSnapshot(monkeypatch):
    from neurova.collaboration.neurflow.execution_engine import WorkflowExecutor
    import neurova.collaboration.neurflow.storage as storageModule

    with _tempStorage() as storage:
        def makePattern(marker):
            return _wf(
                "wf_ver_pattern",
                [
                    _node("start", "builtin:start"),
                    _node("v", "builtin:variable", {"name": "marker", "value": marker}),
                    _node("end", "builtin:end", {"output_mapping": {"marker": "$node.v.output.value"}}),
                ],
                [_edge("e1", "start", "v"), _edge("e2", "v", "end")],
            )

        storage.save_workflow(makePattern("v1"), user_id="u1")
        storage.save_workflow(makePattern("v2"), user_id="u1")
        stale = storage.getWorkflowAtVersion("wf_ver_pattern", 1)
        assert stale is not None and stale.nodes[1].config["value"] == "v1"

        wrapper = _wf(
            "wf_ver_wrapper",
            [
                _node("start", "builtin:start"),
                _node(
                    "sub",
                    "builtin:subflow",
                    {
                        "workflow_id": "wf_ver_pattern",
                        "version": 1,
                        "output_mapping": {"marker": "$outputs.result.marker"},
                    },
                ),
                _node("end", "builtin:end", {"output_mapping": {"marker": "$node.sub.output.marker"}}),
            ],
            [_edge("e1", "start", "sub"), _edge("e2", "sub", "end")],
        )
        monkeypatch.setattr(storageModule, "NeurflowStorage", lambda *a, **k: storage)
        instance = await WorkflowExecutor().execute(wrapper, inputs={})
        assert instance.status.value == "completed", instance.error
        assert instance.outputs["result"]["marker"] == "v1"

