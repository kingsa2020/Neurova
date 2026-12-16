# -*- coding: utf-8 -*-
"""A11-02 + N-16-01 红灯：context 端点必须按 agent 属主门鉴权。

根因：/context/inject/reflection、/inject/memories、/inject/hot、/build、
/build/v2、/workspace、/workspace/conflicts、/composition、/budget、
/diagnose/structure 只挂 get_current_user（登录门），按调用方传入的 agent_id
直接读反思日志/记忆/工作区投影/上下文组成，或向他人活池写入；_get_context_builder
对已载 agent 直接返回其编排器池、不比对调用者 user_id。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

OWNERS = {"victim": "alice", "mine": "bob"}


@pytest.fixture()
def app_env(monkeypatch):
    from neurova.api.endpoints import context as ctx_mod
    from neurova.api import agent_access
    from neurova.context.composition import reset_composition
    from neurova.context.budget_report import resetContextBudget

    reset_composition()
    resetContextBudget()
    monkeypatch.setattr(agent_access, "agentOwnerById", lambda aid: OWNERS.get(str(aid or "")))

    app = FastAPI()
    app.include_router(ctx_mod.router, prefix="/v1/context")
    holder = {"user": {"user_id": "bob", "username": "bob", "role": "user", "neuser_id": "bob"}}
    app.dependency_overrides[ctx_mod.get_current_user] = lambda: holder["user"]

    def asUser(uid, role="user"):
        holder["user"] = {"user_id": uid, "username": uid, "role": role, "neuser_id": uid}

    yield SimpleNamespace(client=TestClient(app), asUser=asUser, ctx=ctx_mod)
    reset_composition()
    resetContextBudget()


class _Pool:
    def __init__(self):
        self.added = []

    def add_context(self, item):
        self.added.append(item)

    def build_context_for_model(self, model):
        return [{"role": "user", "content": "ctx", "source": "user_input"}]


def _fakeAgent():
    return SimpleNamespace(
        growth_log_manager=SimpleNamespace(read_logs=lambda limit: []),
        memory_manager=SimpleNamespace(
            search_memories=lambda query, limit: [],
            get_hot_memories=lambda limit: [],
        ),
        build_context=AsyncMock(return_value=[{"role": "system", "content": "sys"}]),
        unified_injector=None,
    )


@pytest.mark.parametrize("path,body", [
    ("/v1/context/build", {"agent_id": "victim", "user_input": "steal"}),
    ("/v1/context/build/v2", {"agent_id": "victim", "user_input": "steal"}),
])
def testNonOwnerCannotBuildOnVictimAgent(app_env, path, body):
    pool = _Pool()
    app_env.asUser("bob")
    with patch.object(app_env.ctx, "_get_context_builder", return_value=pool), patch.object(
        app_env.ctx, "_get_agent", return_value=_fakeAgent()
    ):
        resp = app_env.client.post(path, json=body)
    assert resp.status_code == 403, f"{path} 非属主未被拒：{resp.status_code} {resp.text[:120]}"
    assert pool.added == [], "被拒不得到他人上下文池写入"


@pytest.mark.parametrize("path", [
    "/v1/context/inject/reflection",
    "/v1/context/inject/memories",
    "/v1/context/inject/hot",
])
def testNonOwnerCannotInjectFromVictimAgent(app_env, path):
    app_env.asUser("bob")
    with patch.object(app_env.ctx, "_get_agent", return_value=_fakeAgent()):
        resp = app_env.client.get(path, params={"agent_id": "victim"})
    assert resp.status_code == 403, f"{path} 非属主未被拒：{resp.status_code} {resp.text[:120]}"


@pytest.mark.parametrize("path,params", [
    ("/v1/context/workspace", {"agent_id": "victim", "session_id": "s1"}),
    ("/v1/context/composition", {"agent_id": "victim"}),
    ("/v1/context/budget", {"agent_id": "victim"}),
    ("/v1/context/diagnose/structure", {"session_id": "s-victim", "agent_id": "victim"}),
])
def testNonOwnerCannotReadVictimContextFaces(app_env, path, params):
    from tests.unit.context.test_workspaceState import _pool
    from neurova.context.composition import measure_composition
    from neurova.context.budget_report import recordContextBudget

    app_env.asUser("bob")
    measure_composition("victim", [{"role": "user", "content": "secret"}], None)
    recordContextBudget("victim", {"soul": "secret"})
    fakeDiagnosis = SimpleNamespace(
        agent_id="victim",
        checked={"session_found": True},
        to_dict=lambda detailLimit=50: {"healthy": True},
    )
    with patch.object(app_env.ctx, "_get_context_builder", return_value=_pool()), patch(
        "neurova.context.structure_doctor.diagnoseSession", return_value=fakeDiagnosis
    ):
        resp = app_env.client.get(path, params=params)
    assert resp.status_code == 403, f"{path} 非属主未被拒：{resp.status_code} {resp.text[:120]}"


def testNonOwnerCannotReadVictimWorkspaceConflicts(app_env):
    app_env.asUser("bob")
    with patch(
        "neurova.context.workspace_conflicts.loadWorkspaceConflicts",
        return_value=[{"conflictId": "c1", "sessionId": "s-victim"}],
    ), patch(
        "neurova.context.structure_doctor._findAgentIdForSession", return_value="victim"
    ), patch(
        "neurova.session_manager.get_session_manager", return_value=object()
    ):
        resp = app_env.client.get("/v1/context/workspace/conflicts", params={"session_id": "s-victim"})
    assert resp.status_code == 403, f"非属主读他人工作区冲突未被拒：{resp.status_code} {resp.text[:120]}"
    assert "c1" not in resp.text


def testNonAdminCannotListAllWorkspaceConflicts(app_env):
    app_env.asUser("bob")
    with patch(
        "neurova.context.workspace_conflicts.loadWorkspaceConflicts",
        return_value=[{"conflictId": "c1", "sessionId": "s-victim"}],
    ):
        resp = app_env.client.get("/v1/context/workspace/conflicts")
    assert resp.status_code == 403, f"非 admin 全量冲突列表未被拒：{resp.status_code} {resp.text[:120]}"


def testOwnerCanUseOwnContextFaces(app_env):
    from tests.unit.context.test_workspaceState import _pool

    app_env.asUser("bob")
    with patch.object(app_env.ctx, "_get_agent", return_value=_fakeAgent()):
        r1 = app_env.client.get("/v1/context/inject/reflection", params={"agent_id": "mine"})
    assert r1.status_code == 200, r1.text
    with patch.object(app_env.ctx, "_get_context_builder", return_value=_pool()), patch.object(
        app_env.ctx, "_get_agent", return_value=_fakeAgent()
    ):
        r2 = app_env.client.get("/v1/context/workspace", params={"agent_id": "mine", "session_id": "s1"})
        r3 = app_env.client.post("/v1/context/build", json={"agent_id": "mine", "user_input": "hi"})
    assert r2.status_code == 200, r2.text
    assert r3.status_code == 200, r3.text


def testGetContextBuilderRefusesCrossUserAgentPool(monkeypatch):
    from neurova.api.endpoints import context as ctx_mod
    from neurova.context_pool import ContextPool
    from neurova.context_pool_registry import get_registry

    get_registry().reset()
    pool = ContextPool(user_id="alice", agent_id="a1", session_id=None)
    agent = SimpleNamespace(context_orchestrator=SimpleNamespace(context_pool=pool))
    monkeypatch.setattr(ctx_mod, "_get_agent", lambda aid: agent)

    assert ctx_mod._get_context_builder(user_id="alice", agent_id="a1", session_id=None) is pool
    other = ctx_mod._get_context_builder(user_id="bob", agent_id="a1", session_id=None)
    assert other is not pool, "跨用户请求拿到了他人 agent 的编排器池"
    assert getattr(other, "user_id", None) == "bob"
    get_registry().reset()
