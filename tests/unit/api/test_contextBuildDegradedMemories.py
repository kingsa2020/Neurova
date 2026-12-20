# -*- coding: utf-8 -*-
"""HS-28 `/api/context/build` 端点降级面记忆上下文补齐（升级计划 波 1）。

根因：`/build` 与 `/build/v2` 的降级分支挂在 `agent.unified_injector` /
`agent.build_context` 上——真实 `Agent` 两者皆无（实装点是
`agent.context_builder._unified_injector` 与 `context_orchestrator`），于是真机降级
只剩纯用户输入兜底；旧 `memories=[]` 写死与 `builder._auto_retrieve_memories`
吞异常→[] 是同根两处。

钉住的契约：
- 降级分支从真装配单源（`agent.context_builder._unified_injector`，退回
  `agent.unified_injector` / `agent.context_orchestrator._unifiedInjector`）取同作用域
  记忆（经 `retrieve_memories`，含常驻答案短路）并注入上下文；
- 检索失败显式暴露 `degraded_reason`（`memory_retrieval_failed: ...`），不静默吞成 []；
- 跨用户：bob 的请求拿不到 alice 的记忆；
- 旧 fake（仅 `agent.build_context`）兼容路径保持。
"""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _makeApp(agent, monkeypatch, current_user, owner="alice"):
    from neurova.api import agent_access
    from neurova.api.endpoints import context as ctx_mod

    monkeypatch.setattr(agent_access, "agentOwnerById", lambda aid: owner)
    monkeypatch.setattr(ctx_mod, "_get_context_builder", lambda **kw: None)
    monkeypatch.setattr(ctx_mod, "_get_agent", lambda agent_id="": agent)
    app = FastAPI()
    app.include_router(ctx_mod.router, prefix="/v1/context")
    app.dependency_overrides[ctx_mod.get_current_user] = lambda: dict(current_user)
    return TestClient(app)


def _realAgent(tmp_path):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager
    from neurova.context.injector import UnifiedContextInjector

    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agentA")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        manager.remember("发布窗口约定：每周五上午发布版本", memory_type="episodic")
    injector = UnifiedContextInjector(memory_manager=manager, enable_cache=False)
    # 真实 Agent 的装配形态：注入器挂在 context_builder._unified_injector 上
    agent = SimpleNamespace(
        context_builder=SimpleNamespace(_unified_injector=injector),
        memory_manager=manager,
        soul="",
    )
    return agent, manager, injector


class _BrokenManager:
    """只提供最小面的破检索管理器：recall/get_memories 恒抛，验诚实降级。"""

    agent_id = "agentA"

    def request_scope(self, **kwargs):
        return nullcontext()

    def memoryScope(self):
        return ("alice", "alice")

    def recall(self, *args, **kwargs):
        raise RuntimeError("search backend down")

    def get_memories(self, *args, **kwargs):
        raise RuntimeError("search backend down")


@pytest.mark.parametrize("path", ["/v1/context/build", "/v1/context/build/v2"])
def test_degradedBranchInjectsScopedMemories(path, tmp_path, monkeypatch):
    agent, _manager, _injector = _realAgent(tmp_path)
    client = _makeApp(agent, monkeypatch, {
        "user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice",
    })
    resp = client.post(path, json={"agent_id": "agentA", "user_input": "发布窗口约定是什么"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 「每周五上午发布版本」只在记忆正文、不在用户输入里——避免被回显的用户输入假绿
    assert "每周五上午发布版本" in body.get("content", ""), f"降级分支未注入同作用域记忆: {body.get('content')[:300]}"
    assert body.get("degraded_reason") in (None, ""), body.get("degraded_reason")


@pytest.mark.parametrize("path", ["/v1/context/build", "/v1/context/build/v2"])
def test_degradedRetrievalFailureExposesReason(path, monkeypatch):
    from neurova.context.injector import UnifiedContextInjector

    injector = UnifiedContextInjector(memory_manager=_BrokenManager(), enable_cache=False)
    agent = SimpleNamespace(
        context_builder=SimpleNamespace(_unified_injector=injector),
        memory_manager=_BrokenManager(),
        soul="",
    )
    client = _makeApp(agent, monkeypatch, {
        "user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice",
    })
    resp = client.post(path, json={"agent_id": "agentA", "user_input": "发布窗口约定是什么"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    reason = str(body.get("degraded_reason") or "")
    assert "memory_retrieval_failed" in reason, f"失败被静默吞掉: {body}"
    assert "search backend down" in reason, reason
    assert "content" in body


def test_degradedBranchDoesNotLeakOtherUserMemories(tmp_path, monkeypatch):
    agent, _manager, _injector = _realAgent(tmp_path)
    client = _makeApp(
        agent, monkeypatch,
        {"user_id": "bob", "username": "bob", "role": "user", "neuser_id": "bob"},
        owner="bob",
    )
    resp = client.post(
        "/v1/context/build/v2",
        json={"agent_id": "agentA", "user_input": "发布窗口约定是什么"},
    )
    assert resp.status_code == 200, resp.text
    assert "每周五上午发布版本" not in resp.json().get("content", ""), "跨用户泄露了 alice 的记忆"


def test_legacyFakeBuildContextPathStillWorks(monkeypatch):
    """兼容旧 fake：无注入器、仅有 agent.build_context 时保持原降级路径。"""
    from neurova.api.endpoints import context as ctx_mod

    async def fakeBuildContext(user_input, **kwargs):
        return [{"role": "system", "content": "sys"}, {"role": "user", "content": user_input}]

    agent = SimpleNamespace(build_context=fakeBuildContext, unified_injector=None)
    client = _makeApp(agent, monkeypatch, {
        "user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice",
    })
    resp = client.post("/v1/context/build", json={"agent_id": "agentA", "user_input": "问题"})
    assert resp.status_code == 200, resp.text
    assert "问题" in resp.json().get("content", "")
