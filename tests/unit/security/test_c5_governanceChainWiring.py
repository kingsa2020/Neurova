# -*- coding: utf-8 -*-
"""C5 治理链旁路与技能/工具端点属主门（红→绿）。

根因（2026-12-17 全仓审计 C5 / F-02 / F-11 / F-16）：
- ToolSequenceSkill.execute 直接调 ToolRouter.execute，内置工具落 `_execute_builtin_tool`，
  绕过 ToolExecutor._execute_single_tool 的治理预检/审批/hooks/journal/幂等/重试/凭证门；
- 文本工具调用 / MCP CUA 导出 / 脚本化工作流子调用直调 `_execute_single_tool`，
  绕过 `ToolExecutor.execute` 的幂等缓存、重试守卫与工具调用账本；
- `/skills/{id}/execute`、`/skills/learn` 与 `/tool-layers/tools/execute` 固定操作默认
  Agent，却不校验默认 Agent 属主，任意登录用户可借默认 Agent 执行技能/工具、写其记忆。
"""

from __future__ import annotations

import os

os.environ.setdefault("NEUROVA_JWT_SECRET", "test_secret_for_c5_governance_chain")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_for_c5_governance_chain")

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from neurova.skills.models import Skill, SkillResult
from neurova.skills.runtime import SkillRegistry, ToolSequenceSkill
from neurova.tool_layers.tool_router import ToolRouter
from neurova.tool_executor import ToolExecutor


class _ProbeSkill(Skill):
    def __init__(self, name: str = "probe_skill") -> None:
        super().__init__(name=name, description="probe")

    async def execute(self, params, context=None):
        return SkillResult(success=True, data={"params": dict(params or {})})


class TestToolSequenceUsesExecutorPipeline:
    @pytest.mark.asyncio
    async def testStepCallsExecutorExecuteWhenRouterBound(self):
        router = ToolRouter()
        executor = SimpleNamespace(
            execute=AsyncMock(return_value={"success": True, "result": {"answer": 42}})
        )
        router.set_tool_executor(executor)
        skill = ToolSequenceSkill(
            name="seq_via_execute",
            description="auto",
            tool_sequence=[{"tool": "memory_search", "params": {"query": "x"}}],
            tool_router=router,
        )

        result = await skill.execute({})

        assert result.success is True, result.error
        executor.execute.assert_awaited_once_with("memory_search", {"query": "x"})
        assert result.data[0] == {"answer": 42}

    @pytest.mark.asyncio
    async def testStepFailureFromExecutorIsHonest(self):
        router = ToolRouter()
        executor = SimpleNamespace(
            execute=AsyncMock(return_value={"error": "治理预检拒绝", "code": "governance_denied"})
        )
        router.set_tool_executor(executor)
        skill = ToolSequenceSkill(
            name="seq_denied",
            description="auto",
            tool_sequence=[{"tool": "file_write", "params": {"file_path": "x"}}],
            tool_router=router,
        )

        result = await skill.execute({})

        assert result.success is False
        assert "治理预检拒绝" in (result.error or "")


class TestTextToolCallsUseFullExecute:
    @pytest.fixture()
    def executor(self):
        ex = ToolExecutor(MagicMock())
        ex.execute = AsyncMock(return_value={"ok": True})
        ex._execute_single_tool = AsyncMock(return_value={"old_direct": True})
        return ex

    @pytest.mark.asyncio
    async def testTextModeGoesThroughExecute(self, executor):
        await executor._execute_from_text('[TOOL_CALL:memory_search({"query": "x"})]', "q")

        assert executor.execute.await_count == 1
        assert executor._execute_single_tool.await_count == 0, (
            "文本工具调用仍直调 _execute_single_tool，绕过幂等/重试/账本")

    @pytest.mark.asyncio
    async def testListModeGoesThroughExecute(self, executor):
        await executor.execute_text_tool_calls([
            {"id": "c1", "function": {"name": "memory_search", "arguments": '{"query": "x"}'}}
        ])

        assert executor.execute.await_count == 1
        assert executor._execute_single_tool.await_count == 0


class _FakeAgent:
    def __init__(self):
        self.chat_calls = []

    async def chat(self, user_input, **kw):
        self.chat_calls.append((user_input, kw))
        return {"reply": "done", "success": True}


class TestMcpComputerUsesFullExecute:
    @pytest.mark.asyncio
    async def testMcpComputerCallsExecutorExecute(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_CUA_MCP_EXPORT", "1")
        from neurova.tool_layers.mcp_server import NeurovaMCPServer

        sentinel = {"success": True, "screen": {"width": 1}}
        execute_calls = []
        single_calls = []

        async def fakeExecute(self, tool_name, params):
            execute_calls.append((tool_name, params))
            return sentinel

        async def fakeSingle(self, tool_name, params, skip_governance=False):
            single_calls.append((tool_name, params))
            return {"old_direct": True}

        monkeypatch.setattr(ToolExecutor, "execute", fakeExecute)
        monkeypatch.setattr(ToolExecutor, "_execute_single_tool", fakeSingle)
        srv = NeurovaMCPServer(agent_ref=_FakeAgent())

        out = await srv.call_tool("computer_screenshot", {"region": "x"})

        assert out == sentinel
        assert execute_calls == [("computer_screenshot", {"region": "x"})]
        assert single_calls == [], "MCP CUA 仍绕过完整 execute 管道"


class TestScriptedWorkflowSubcallUsesFullExecute:
    @pytest.mark.asyncio
    async def testCallToolGoesThroughExecute(self):
        executor = ToolExecutor.__new__(ToolExecutor)
        executor.execute = AsyncMock(return_value={"marker": "via-execute"})
        executor._execute_single_tool = AsyncMock(return_value={"marker": "direct"})
        script = (
            "async def main(ctx):\n"
            "    r = await ctx.callTool('file_read', {'file_path': 'x'})\n"
            "    ctx.log(str(r))\n"
        )

        result = await executor._execute_scripted_workflow({"script": script})

        assert result["success"] is True, result
        assert any("via-execute" in str(line) for line in (result.get("logs") or [])), (
            f"脚本子调用未走 execute 完整管道：{result}")
        assert executor._execute_single_tool.await_count == 0


def _skillClient(monkeypatch, registry, role="user", userId="u_owner"):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.auth import get_current_user
    from neurova.api.endpoints import skill as skillModule

    monkeypatch.setattr("neurova.skills.get_skill_registry", lambda *a, **k: registry)
    app = FastAPI()
    app.include_router(skillModule.router, prefix="/api/v1/skills")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": userId, "username": role, "role": role,
    }
    return TestClient(app)


class TestSkillEndpointOwnerGate:
    def _registry(self):
        registry = SkillRegistry()
        probe = _ProbeSkill()
        registry.register(probe)
        return registry

    def _agent(self):
        executor = MagicMock()
        executor.execute_skill_tool = AsyncMock(return_value={"success": True, "data": {"ok": 1}})
        executor._result_is_success = lambda payload: True
        agent = MagicMock()
        agent.tool_executor = executor
        return agent, executor

    def testExecuteRejectsNonOwnerOfDefaultAgent(self, monkeypatch):
        from neurova.api.endpoints import skill as skillModule

        agent, executor = self._agent()
        monkeypatch.setattr(skillModule, "_get_agent", lambda *a, **k: agent)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "u_admin")
        client = _skillClient(monkeypatch, self._registry(), role="user", userId="u_other")

        resp = client.post("/api/v1/skills/probe_skill/execute", json={"parameters": {}})

        assert resp.status_code == 403, resp.text
        assert executor.execute_skill_tool.await_count == 0

    def testExecuteAllowsAdmin(self, monkeypatch):
        from neurova.api.endpoints import skill as skillModule

        agent, executor = self._agent()
        monkeypatch.setattr(skillModule, "_get_agent", lambda *a, **k: agent)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "u_admin")
        client = _skillClient(monkeypatch, self._registry(), role="admin", userId="u_admin")

        resp = client.post("/api/v1/skills/probe_skill/execute", json={"parameters": {}})

        assert resp.status_code == 200, resp.text
        assert executor.execute_skill_tool.await_count == 1

    def testLearnRejectsNonOwnerOfDefaultAgent(self, monkeypatch):
        from neurova.api.endpoints import skill as skillModule

        monkeypatch.setattr(skillModule, "_get_agent", lambda *a, **k: None)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "u_admin")
        client = _skillClient(monkeypatch, self._registry(), role="user", userId="u_other")

        resp = client.post(
            "/api/v1/skills/learn",
            json={"messages": [{"role": "user", "content": "hi"}]},
        )

        assert resp.status_code == 403, resp.text


class TestToolLayersExecuteOwnerGate:
    def _client(self, role, userId):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.auth import get_current_user
        from neurova.api.endpoints import tool_layers

        app = FastAPI()
        app.include_router(tool_layers.router, prefix="/v1/tool-layers")
        app.dependency_overrides[get_current_user] = lambda: {
            "user_id": userId, "username": role, "role": role,
        }
        return TestClient(app)

    def testExecuteToolRejectsNonOwnerOfDefaultAgent(self, monkeypatch):
        from neurova.api.endpoints import tool_layers

        executor = MagicMock()
        executor.execute = AsyncMock(return_value={"success": True})
        executor._result_is_success = lambda payload: True
        agent = MagicMock()
        agent.tool_executor = executor
        engine = MagicMock()
        engine.get_tool = MagicMock(return_value=None)
        monkeypatch.setattr(tool_layers, "get_tool_engine", lambda: engine)
        monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda *a, **k: agent)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "u_admin")
        client = self._client("user", "u_other")

        resp = client.post(
            "/v1/tool-layers/tools/execute",
            json={"tool_name": "memory_search", "arguments": {}},
        )

        assert resp.status_code == 403, resp.text
        assert executor.execute.await_count == 0

    def testExecuteToolAllowsOwner(self, monkeypatch):
        from neurova.api.endpoints import tool_layers

        executor = MagicMock()
        executor.execute = AsyncMock(return_value={"success": True})
        executor._result_is_success = lambda payload: True
        agent = MagicMock()
        agent.tool_executor = executor
        engine = MagicMock()
        engine.get_tool = MagicMock(return_value=None)
        monkeypatch.setattr(tool_layers, "get_tool_engine", lambda: engine)
        monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda *a, **k: agent)
        monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "u_owner")
        client = self._client("user", "u_owner")

        resp = client.post(
            "/v1/tool-layers/tools/execute",
            json={"tool_name": "memory_search", "arguments": {}},
        )

        assert resp.status_code == 200, resp.text
        assert executor.execute.await_count == 1
