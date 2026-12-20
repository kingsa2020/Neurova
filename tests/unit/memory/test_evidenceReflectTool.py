# -*- coding: utf-8 -*-
"""HS-14 证据式反思问答与引用校验红灯/守卫测试。

覆盖：
1. 未检索先答拒（retrieval_required_before_answer，不调 LLM）；
2. 引用未检索 id / 编造 id / 跨作用域 id 拒绝（含 HTTP 422）；
3. 空证据 → abstain 且不调用 LLM；
4. schema 输出解析（合法/代码围栏/畸形输出不编造答案）；
5. 检索层级：standing answer → consolidated observation → raw memories；
6. 每次 LLM 调用接 HS-16 账本（默认无 prompt 原文）且返回 trace；
7. 开关 NEUROVA_MEMORY_REFLECT=off 禁用；
8. 与 proactive_recall 边界守卫（互不引用）；
9. HTTP POST /api/v1/memory/reflect 作用域权限门 + 工具面注册守卫。
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token
from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(120)

SCOPE_ALICE = ("agent-reflect", "tenant-1", "alice", "direct")
SCOPE_BOB = ("agent-reflect", "tenant-1", "bob", "direct")


def _makeManager(tmp_path, agent_id: str = "agent-reflect") -> MemoryManager:
    return MemoryManager(
        db_path=str(tmp_path / "reflect.db"),
        agent_id=agent_id,
        enable_buffer=False,
    )


def _authHeaders(user_id: str = "alice", neuser_id: str = "tenant-1") -> dict:
    return {
        "Authorization": "Bearer "
        + create_access_token({
            "sub": user_id,
            "user_id": user_id,
            "neuser_id": neuser_id,
            "tenant_id": neuser_id,
            "username": user_id,
            "role": "user",
        })
    }


def test_reflectRefusesAnswerBeforeRetrieval(tmp_path, monkeypatch):
    """必须先检索至少一次才可作答：未检索/空检索集直接拒绝，不调用 LLM。"""
    from neurova.cognitive_layers.memory_layer.evidence_reflect import (
        synthesizeReflectAnswer,
    )

    monkeypatch.delenv("NEUROVA_MEMORY_REFLECT", raising=False)
    manager = _makeManager(tmp_path)
    called = {"count": 0}

    def llmFn(prompt: str) -> str:
        called["count"] += 1
        return json.dumps({"answer": "编造答案", "based_on": ["m-none"], "abstain": False})

    result = synthesizeReflectAnswer(
        manager,
        "报销流程是什么",
        scope=SCOPE_ALICE,
        retrieved_ids=set(),
        llm_fn=llmFn,
    )
    assert result["status"] == "rejected"
    assert result["reason"] == "retrieval_required_before_answer"
    assert result["answer"] == ""
    assert called["count"] == 0, "未检索先答被拒时不得调用 LLM"


def test_reflectRejectsFabricatedAndCrossScopeCitations(tmp_path, monkeypatch):
    """引用未检索 id / 编造 id / 跨作用域 id 均拒绝；合法引用返回 answered。"""
    from neurova.cognitive_layers.memory_layer.evidence_reflect import runEvidenceReflect

    monkeypatch.delenv("NEUROVA_MEMORY_REFLECT", raising=False)
    manager = _makeManager(tmp_path)
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        aliceId = manager.remember("报销审批需要直属上级与财务双签", memory_type="episodic")
    with manager.request_scope(neuser_id="tenant-1", user_id="bob"):
        bobId = manager.remember("Bob 的机密预算方案是 100 万", memory_type="episodic")

    # 1. 编造 id
    fabricated = runEvidenceReflect(
        manager,
        "报销审批流程是什么",
        scope=SCOPE_ALICE,
        llm_fn=lambda prompt: json.dumps({
            "answer": "报销需要双签", "based_on": ["m-fabricated-999"], "abstain": False,
        }),
    )
    assert fabricated["status"] == "rejected"
    assert "invalid_citations" in fabricated["reason"]
    assert fabricated["answer"] == ""

    # 2. 跨作用域 id（Bob 记忆不在 Alice 检索集）
    capturedPrompts = []

    def crossScopeLlm(prompt: str) -> str:
        capturedPrompts.append(prompt)
        return json.dumps({
            "answer": "Bob 预算 100 万", "based_on": [bobId], "abstain": False,
        })

    cross = runEvidenceReflect(
        manager, "报销审批流程是什么", scope=SCOPE_ALICE,
        llm_fn=crossScopeLlm,
    )
    assert cross["status"] == "rejected"
    assert "invalid_citations" in cross["reason"]
    assert "Bob 的机密预算方案" not in "\n".join(capturedPrompts), "跨作用域记忆被送进 prompt"

    # 3. 合法引用（本轮检索集内 Alice id）
    valid = runEvidenceReflect(
        manager,
        "报销审批流程是什么",
        scope=SCOPE_ALICE,
        llm_fn=lambda prompt: json.dumps({
            "answer": "报销审批需要直属上级与财务双签",
            "based_on": [aliceId],
            "abstain": False,
            "confidence": 0.9,
        }),
    )
    assert valid["status"] == "answered", valid
    assert valid["answer"] == "报销审批需要直属上级与财务双签"
    assert valid["based_on"] == [aliceId]
    assert aliceId in valid["trace"]["evidence_ids"]
    assert valid["trace"]["question_fingerprint"]


def test_reflectAbstainsOnEmptyEvidenceAndParsesSchema(monkeypatch):
    """空证据 abstain 不调用 LLM；schema 解析容忍围栏且畸形输出不编造答案。"""
    from neurova.cognitive_layers.memory_layer.evidence_reflect import (
        parseReflectResponse,
        runEvidenceReflect,
    )

    monkeypatch.delenv("NEUROVA_MEMORY_REFLECT", raising=False)
    assert parseReflectResponse(
        '```json\n{"answer": "双签", "based_on": ["m1"], "abstain": false, "confidence": 0.8}\n```'
    ) == {"answer": "双签", "based_on": ["m1"], "abstain": False, "confidence": 0.8, "reason": ""}
    assert parseReflectResponse("不是 JSON") is None
    assert parseReflectResponse("[]") is None
    assert parseReflectResponse('{"based_on": ["m1"]}') is None  # 缺 answer

    # 空 manager → 空证据 abstain，且不调用 LLM
    manager = MemoryManager(db_path=":memory:", agent_id="agent-empty", enable_buffer=False)
    called = {"count": 0}

    def llmFn(prompt: str) -> str:
        called["count"] += 1
        return json.dumps({"answer": "强答", "based_on": ["x"], "abstain": False})

    empty = runEvidenceReflect(manager, "毫无记录的问题", scope=SCOPE_ALICE, llm_fn=llmFn)
    assert empty["status"] == "abstained"
    assert empty["reason"] == "insufficient_evidence"
    assert empty["answer"] == "" and empty["based_on"] == []
    assert called["count"] == 0, "空证据 abstain 时不得调用 LLM"


def test_reflectRetrievalHierarchyAndLedgerAndTrace(tmp_path, monkeypatch):
    """检索层级 standing → observation → raw；LLM 调用入 HS-16 账本且默认无原文。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.cognitive_layers.memory_layer.dependency_graph import get_dependency_graph
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
    from neurova.cognitive_layers.memory_layer.evidence_reflect import (
        gatherReflectEvidence,
        runEvidenceReflect,
    )
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        LlmRequestLedgerStore,
        resetLlmRequestLedgerStore,
        setLlmRequestLedgerStoreForTest,
    )

    monkeypatch.delenv("NEUROVA_MEMORY_REFLECT", raising=False)
    manager = _makeManager(tmp_path)
    sa.setStandingGate(True)
    ledgerStore = LlmRequestLedgerStore(db_path=str(tmp_path / "ledger.db"))
    resetLlmRequestLedgerStore()
    setLlmRequestLedgerStoreForTest(ledgerStore)
    try:
        with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
            rawId = manager.remember("报销审批需要直属上级与财务双签", memory_type="episodic")
            sa.upsertStandingAnswer(manager, "报销审批流程", "直属上级与财务双签", [rawId])

        # 在作用域依赖图写入一条 observation（core_schema）
        from neurova.cognitive_layers.memory_layer.dependency_graph import EntityNode
        from neurova.cognitive_layers.memory_layer.observation_contract import (
            recordConsolidatedObservation,
        )

        graph = get_dependency_graph()
        entity = EntityNode(
            id="obs_reflect_1",
            name="报销双签流程",
            entity_type="core_schema",
            agent_id=SCOPE_ALICE[0],
            neuser_id=SCOPE_ALICE[1],
            user_id=SCOPE_ALICE[2],
            chat_scope=SCOPE_ALICE[3],
            metadata={
                "pattern": "报销审批双签流程（归纳产物）",
                "evidence": [rawId],
                "proofCount": 1,
                "refinedAt": "2026-12-20T00:00:00+00:00",
            },
        )
        recordConsolidatedObservation(entity, manager=manager)
        graph.add_entity(entity)

        # 先显式检索一次，确认三层证据结构
        gathered = gatherReflectEvidence(
            manager, "报销审批流程", scope=SCOPE_ALICE, raw_retrieve=lambda q: manager.recall(query=q, limit=5),
        )
        kinds = {e["kind"] for e in gathered["evidence"]}
        assert "standing_answer" in kinds, f"缺少常驻答案层: {gathered['layers']}"
        assert "observation" in kinds, f"缺少归纳观察态层: {gathered['layers']}"
        assert "raw_memory" in kinds, f"缺少原始记忆层: {gathered['layers']}"
        assert rawId in gathered["ids"]

        # 主执行器：真实 llm_fn 合法引用 → 入账本且默认无 prompt 原文
        capturedPrompt = {"text": ""}

        def reflectLlm(prompt: str) -> str:
            capturedPrompt["text"] = prompt
            return json.dumps({
                "answer": "报销审批需要直属上级与财务双签",
                "based_on": [rawId],
                "abstain": False,
                "confidence": 0.95,
            })

        res = runEvidenceReflect(manager, "报销审批流程是什么", scope=SCOPE_ALICE, llm_fn=reflectLlm)
        assert res["status"] == "answered", res
        assert "报销审批需要直属上级与财务双签" in capturedPrompt["text"]
        assert rawId in res["trace"]["evidence_ids"]
        rows = ledgerStore.listEntries(scope=SCOPE_ALICE, limit=10, purpose="reflect")
        assert len(rows) == 1, f"反思调用未入 LLM 账本: {rows}"
        assert rows[0]["prompt"] == "" and rows[0]["reply"] == "", "默认不得落 prompt/reply 原文"
    finally:
        sa.setStandingGate(False)
        setLlmRequestLedgerStoreForTest(None)


def test_reflectSwitchOffAndProactiveBoundaryGuard(tmp_path, monkeypatch):
    """开关 off 禁用；与 proactive_recall 互不引用（显式调用边界守卫）。"""
    import inspect

    from neurova.cognitive_layers.memory_layer import evidence_reflect as reflectMod
    from neurova.cognitive_layers.memory_layer import proactive_recall as proactiveMod
    from neurova.cognitive_layers.memory_layer.evidence_reflect import (
        reflectEnabled,
        runEvidenceReflect,
    )

    monkeypatch.setenv("NEUROVA_MEMORY_REFLECT", "off")
    assert reflectEnabled() is False
    manager = _makeManager(tmp_path)
    res = runEvidenceReflect(manager, "问题", scope=SCOPE_ALICE, llm_fn=lambda p: "{}")
    assert res["status"] == "error" and res["reason"] == "reflect_disabled"
    monkeypatch.delenv("NEUROVA_MEMORY_REFLECT", raising=False)

    proactiveSrc = inspect.getsource(proactiveMod)
    reflectSrc = inspect.getsource(reflectMod)
    assert "evidence_reflect" not in proactiveSrc
    assert "runEvidenceReflect" not in proactiveSrc
    assert "proactive_recall" not in reflectSrc.lower().replace("proactive_recall", "proactive_recall") or (
        "proactive_recall" not in reflectSrc.split('"""')[2] if reflectSrc.count('"""') >= 2 else True
    )
    # 更精确：模块代码体（剔除非 docstring 之外的 import）不得引用 proactive_recall
    codeBody = reflectSrc.split('"""', 2)[-1]
    assert "proactive_recall" not in codeBody, "反思模块代码体不得耦合 proactive_recall"


def test_httpReflectEndpointAndToolRegistered(tmp_path, monkeypatch):
    """HTTP POST /api/v1/memory/reflect 有证据带引用、编造 id 422、跨用户隔离；工具已注册。"""
    monkeypatch.setenv("NEUROVA_JWT_SECRET_KEY", "hs14_http_test_secret_0123456789")
    monkeypatch.delenv("NEUROVA_MEMORY_REFLECT", raising=False)
    from neurova.api.endpoints.memory import reflect as apiMod

    manager = _makeManager(tmp_path, agent_id="default")
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        aliceId = manager.remember("报销审批需要直属上级与财务双签", memory_type="episodic")

    monkeypatch.setattr(apiMod, "_get_memory_manager", lambda agent_id, user: manager)
    app = FastAPI()
    app.include_router(apiMod.router, prefix="/api/v1/memory")
    client = TestClient(app)

    okResp = client.post(
        "/api/v1/memory/reflect?agent_id=default&chat_scope=direct",
        json={"question": "报销审批流程是什么"},
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert okResp.status_code == 200, okResp.text
    okData = okResp.json()["data"]
    assert okData["status"] == "answered", okData
    assert okData["based_on"] and aliceId in okData["based_on"]
    assert "双签" in okData["answer"]

    # 编造 id → 422 拒绝
    badCite = client.post(
        "/api/v1/memory/reflect?agent_id=default&chat_scope=direct",
        json={"question": "报销审批流程是什么", "based_on": ["m-fabricated-xyz"]},
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert badCite.status_code == 422, badCite.text

    # Bob 不同用户作用域看不到 Alice 记忆 → abstain 或 403
    bobResp = client.post(
        "/api/v1/memory/reflect?agent_id=default&chat_scope=direct",
        json={"question": "报销审批流程是什么"},
        headers=_authHeaders("bob", "tenant-1"),
    )
    assert bobResp.status_code in (200, 403)
    if bobResp.status_code == 200:
        assert "双签" not in json.dumps(bobResp.json(), ensure_ascii=False)

    badScope = client.post(
        "/api/v1/memory/reflect?agent_id=default&chat_scope=bad_scope",
        json={"question": "报销审批流程是什么"},
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert badScope.status_code == 422

    # 工具面注册守卫
    from neurova.builtin_tools import get_builtin_tool_params, get_registered_tool_names
    from neurova.tools.catalog import get_tool_def

    assert "memory_reflect" in get_registered_tool_names()
    params = get_builtin_tool_params("memory_reflect")
    assert params and "question" in params["parameters"]["required"]
    toolDef = get_tool_def("memory_reflect")
    assert toolDef is not None and toolDef.read_only is True
    from neurova.tool_layers.tool_executor_impl import ToolExecutor

    assert ToolExecutor._builtin_dispatch.get("memory_reflect") == "_execute_memory_reflect"

def test_productionEndpointAndToolWireAgentLlm(tmp_path, monkeypatch):
    """HS-14 生产入口闭环：HTTP 与 memory_reflect 工具在 agent 有 llm_client 时走 LLM 反思路径。"""
    import asyncio

    monkeypatch.setenv("NEUROVA_JWT_SECRET_KEY", "hs14_llm_wire_test_secret_0123456789")
    monkeypatch.delenv("NEUROVA_MEMORY_REFLECT", raising=False)
    from neurova.api.endpoints.memory import reflect as apiMod

    manager = _makeManager(tmp_path, agent_id="default")
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        aliceId = manager.remember("报销审批需要直属上级与财务双签", memory_type="episodic")

    calls = []

    class FakeClient:
        async def chat(self, messages, **kwargs):
            calls.append(messages[-1]["content"])
            return SimpleNamespace(content=json.dumps({
                "answer": "LLM 证据答案：报销需要直属上级与财务双签",
                "based_on": [aliceId],
                "abstain": False,
                "confidence": 0.9,
                "reason": "",
            }, ensure_ascii=False))

    agent = SimpleNamespace(
        agent_id="default", llm_client=FakeClient(), memory_manager=manager,
    )
    monkeypatch.setattr(apiMod, "_get_memory_manager", lambda agent_id, user: manager)
    import neurova.api.endpoints as endpointsModule

    monkeypatch.setattr(endpointsModule, "get_agent_instance", lambda agent_id="": agent)
    app = FastAPI()
    app.include_router(apiMod.router, prefix="/api/v1/memory")
    client = TestClient(app)
    resp = client.post(
        "/api/v1/memory/reflect?agent_id=default&chat_scope=direct",
        json={"question": "报销审批流程是什么"},
        headers=_authHeaders("alice", "tenant-1"),
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "answered", data
    assert "LLM 证据答案" in data["answer"], data
    assert len(calls) == 1, "HTTP 有 agent llm_client 时必须走 LLM 反思路径"

    from neurova.core.identity_context import clear_request_user_id, set_request_user_id
    from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope
    from neurova.tool_layers.memory_tools import MemoryToolsMixin

    class _Tools(MemoryToolsMixin):
        pass

    tools = _Tools()
    tools._agent = agent
    prevChatScope = get_turn_chat_scope()
    clear_request_user_id()
    set_request_user_id("alice")
    set_turn_chat_scope("direct")
    try:
        with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
            toolRes = asyncio.run(tools._execute_memory_reflect({
                "question": "报销审批流程是什么",
            }))
    finally:
        clear_request_user_id()
        set_turn_chat_scope(prevChatScope)
    assert toolRes.get("success") is True, toolRes
    assert "LLM 证据答案" in str(toolRes.get("answer") or ""), toolRes
    assert len(calls) == 2, "memory_reflect 工具有 agent llm_client 时必须走 LLM 反思路径"

def test_reflectMalformedLlmOutputRecordsFailedLedger(tmp_path, monkeypatch):
    """LLM 输出畸形时账本如实记 failed/parse（不伪装 ok）。"""
    from neurova.cognitive_layers.memory_layer.evidence_reflect import runEvidenceReflect
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        LlmRequestLedgerStore,
        resetLlmRequestLedgerStore,
        setLlmRequestLedgerStoreForTest,
    )

    monkeypatch.delenv("NEUROVA_MEMORY_REFLECT", raising=False)
    manager = _makeManager(tmp_path)
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        manager.remember("报销审批需要直属上级与财务双签", memory_type="episodic")
    ledger = LlmRequestLedgerStore(db_path=str(tmp_path / "reflect-ledger.db"))
    resetLlmRequestLedgerStore()
    setLlmRequestLedgerStoreForTest(ledger)
    try:
        result = runEvidenceReflect(
            manager, "报销审批流程是什么", scope=SCOPE_ALICE,
            llm_fn=lambda prompt: "not-a-json-answer",
        )
        assert result["status"] == "rejected"
        assert result["reason"] == "invalid_response_schema"
        rows = ledger.listEntries(scope=SCOPE_ALICE, limit=10, purpose="reflect")
        assert rows and rows[0]["status"] == "failed" and rows[0]["error_kind"] == "parse"
    finally:
        setLlmRequestLedgerStoreForTest(None)
