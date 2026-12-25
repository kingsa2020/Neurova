# -*- coding: utf-8 -*-
"""RA-9 CUA MCP 导出面安全收口。

裁定（能力优先 + 向后兼容）：CUA 导出仍默认关；开启后缺省保留存量全量能力
（NEUROVA_CUA_MCP_SCOPES 未设 = legacy 全量），显式配置 scope 白名单后按
readonly / gui / terminal / remote 授权（只读观察面恒可用；空值=仅只读）。
同时补：ToolAnnotations 从既有声明投影、请求体/深度/在途限额、工具输出有界、
run_computer_task 预算、未知工具 did_you_mean、人类控制入口零导出。
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest

from neurova.tool_layers.mcp_server import NeurovaMCPServer


class FakeAgent:
    def __init__(self):
        self.chat_calls = []

    async def chat(self, user_input, **kw):
        self.chat_calls.append((user_input, kw))
        return {"reply": f"done: {user_input}", "success": True}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("NEUROVA_CUA_MCP_EXPORT", "1")
    monkeypatch.delenv("NEUROVA_CUA_MCP_SCOPES", raising=False)


def _names(server):
    return [t["name"] for t in server.list_tools()]


class TestAnnotationsProjection:
    def test_annotations_match_declaration_for_every_exported_tool(self, enabled):
        from neurova.builtin_tools import get_builtin_tool_capability

        server = NeurovaMCPServer(agent_ref=FakeAgent())
        tools = server.list_tools()
        computer_tools = [t for t in tools if t["name"].startswith("computer_")]
        assert computer_tools
        for tool in computer_tools:
            ann = tool.get("annotations")
            assert isinstance(ann, dict), tool["name"]
            cap = get_builtin_tool_capability(tool["name"])
            expectedReadOnly = bool(cap.readOnly) if cap is not None else False
            assert ann["readOnlyHint"] is expectedReadOnly, tool["name"]
            assert ann["destructiveHint"] is (not expectedReadOnly), tool["name"]
            assert ann["openWorldHint"] is True, tool["name"]
        task = next(t for t in tools if t["name"] == "run_computer_task")
        assert task["annotations"]["readOnlyHint"] is False
        assert task["annotations"]["destructiveHint"] is True
        assert task["annotations"]["openWorldHint"] is True


class TestScopes:
    def test_readonly_scope_exports_only_readonly_tools(self, enabled, monkeypatch):
        monkeypatch.setenv("NEUROVA_CUA_MCP_SCOPES", "readonly")
        server = NeurovaMCPServer(agent_ref=FakeAgent())
        names = _names(server)
        assert "computer_screenshot" in names
        assert "computer_dom_snapshot" in names
        assert "computer_click" not in names
        assert "computer_shell" not in names
        assert "computer_ssh_exec" not in names
        assert "computer_remote_open" not in names
        assert "run_computer_task" not in names

    def test_empty_scopes_default_to_readonly(self, enabled, monkeypatch):
        monkeypatch.setenv("NEUROVA_CUA_MCP_SCOPES", "")
        names = _names(NeurovaMCPServer(agent_ref=FakeAgent()))
        assert "computer_screenshot" in names
        assert "computer_shell" not in names
        assert "computer_click" not in names

    def test_unset_scopes_keeps_legacy_full_capability(self, enabled):
        from neurova.tool_layers.mcp_server import NeurovaMCPServer as Core, McpCaller

        server = Core(agent_ref=FakeAgent())
        names = _names(server)
        assert {"computer_screenshot", "computer_click", "computer_shell",
                "computer_ssh_exec", "run_computer_task"} <= set(names)

    @pytest.mark.asyncio
    async def test_scope_denied_call_is_structured(self, enabled, monkeypatch):
        monkeypatch.setenv("NEUROVA_CUA_MCP_SCOPES", "readonly")
        server = NeurovaMCPServer(agent_ref=FakeAgent())
        out = await server.call_tool("computer_shell", {"command": "echo hi"})
        assert out.get("isError") is True, out
        assert "scope" in out.get("error", "").lower() or "授权" in out.get("error", "")
        assert "terminal" in out.get("error", "")

    @pytest.mark.asyncio
    async def test_gui_scope_allows_gui_but_not_terminal_remote(self, enabled, monkeypatch):
        monkeypatch.setenv("NEUROVA_CUA_MCP_SCOPES", "gui")
        server = NeurovaMCPServer(agent_ref=FakeAgent())
        names = _names(server)
        assert "computer_click" in names and "computer_type" in names
        assert "computer_screenshot" in names  # 观察面恒可用
        assert "computer_shell" not in names
        assert "computer_ssh_exec" not in names
        assert "computer_remote_open" not in names
        out = await server.call_tool("computer_shell", {"command": "echo hi"})
        assert out.get("isError") is True

    @pytest.mark.asyncio
    async def test_terminal_scope_allows_shell_but_not_gui_remote(self, enabled, monkeypatch):
        monkeypatch.setenv("NEUROVA_CUA_MCP_SCOPES", "terminal")
        from neurova.tool_executor import ToolExecutor

        async def fakeExec(self, tool_name, params):
            return {"success": True, "stdout": "ok"}

        monkeypatch.setattr(ToolExecutor, "execute", fakeExec)
        server = NeurovaMCPServer(agent_ref=FakeAgent())
        names = _names(server)
        assert "computer_shell" in names
        assert "computer_doc_edit" in names
        assert "computer_click" not in names
        assert "computer_ssh_exec" not in names
        out = await server.call_tool("computer_shell", {"command": "echo ok"})
        assert out.get("success") is True

    @pytest.mark.asyncio
    async def test_remote_scope_allows_ssh_and_remote_session_tools(self, enabled, monkeypatch):
        monkeypatch.setenv("NEUROVA_CUA_MCP_SCOPES", "remote")
        names = _names(NeurovaMCPServer(agent_ref=FakeAgent()))
        assert "computer_ssh_exec" in names
        assert "computer_remote_open" in names
        assert "computer_shell" not in names
        assert "computer_click" not in names


class TestDidYouMean:
    @pytest.mark.asyncio
    async def test_unknown_computer_tool_suggests_closest(self, enabled):
        server = NeurovaMCPServer(agent_ref=FakeAgent())
        out = await server.call_tool("computer_clickk", {})
        assert out.get("isError") is True
        assert "computer_click" in out.get("error", "")


class TestHumanControlSurfaceNotExported:
    def test_no_pause_or_mode_tools_exported(self, enabled):
        names = set(_names(NeurovaMCPServer(agent_ref=FakeAgent())))
        for forbidden in ("ui_set_human_pause", "computer_desktop_pause",
                          "computer_desktop_emergency_stop", "computer_control_mode",
                          "set_control_mode", "computer_remote_set_mode"):
            assert forbidden not in names


class TestTaskBudget:
    @pytest.mark.asyncio
    async def test_task_times_out_with_structured_error(self, enabled, monkeypatch):
        monkeypatch.setenv("NEUROVA_CUA_MCP_TASK_TIMEOUT_SECONDS", "0.05")

        class SlowAgent(FakeAgent):
            async def chat(self, user_input, **kw):
                await asyncio.sleep(1.0)
                return {"reply": "late", "success": True}

        server = NeurovaMCPServer(agent_ref=SlowAgent())
        out = await server.call_tool("run_computer_task", {"goal": "打开记事本"})
        assert out.get("isError") is True, out
        assert "超时" in out.get("error", "") or "timeout" in out.get("error", "").lower()

    @pytest.mark.asyncio
    async def test_oversized_goal_rejected(self, enabled):
        server = NeurovaMCPServer(agent_ref=FakeAgent())
        out = await server.call_tool("run_computer_task", {"goal": "x" * 10000})
        assert out.get("isError") is True
        assert "goal" in out.get("error", "")


class TestOutputBounded:
    @pytest.mark.asyncio
    async def test_huge_tool_result_is_bounded_and_marked(self, enabled, monkeypatch):
        from neurova.tool_executor import ToolExecutor

        async def hugeExec(self, tool_name, params):
            return {"success": True, "stdout": "A" * 500_000}

        monkeypatch.setattr(ToolExecutor, "execute", hugeExec)
        server = NeurovaMCPServer(agent_ref=FakeAgent())
        out = await server.call_tool("computer_shell", {"command": "yes"})
        assert isinstance(out, dict)
        blob = json.dumps(out, ensure_ascii=False)
        assert len(blob) < 260_000, f"输出未截断: {len(blob)}"
        assert out.get("truncated") is True, out.keys()


class TestTransportLimits:
    @pytest.fixture
    def face(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api import auth as nf_auth
        from neurova.api.endpoints import mcp_server_api

        stub = [
            {"name": "workflow:alpha", "description": "A",
             "inputSchema": {"type": "object"}},
        ]

        class _Stub(NeurovaMCPServer):
            def list_tools(self, caller=None):
                return list(stub)

            async def call_tool(self, name, arguments=None, caller=None):
                return {"success": True, "result": {"name": name}}

        monkeypatch.setattr(mcp_server_api, "_get_mcp_server", lambda: _Stub())
        app = FastAPI()
        mcp_server_api.mountFace(app, "/api/v1/mcp", "Neurova MCP Server Face")
        token = nf_auth.create_access_token(
            {"sub": "judge", "neuser_id": "judge", "role": "user"})
        with TestClient(app) as client:
            yield client, {"Authorization": f"Bearer {token}"}

    def test_request_body_over_512k_rejected(self, face):
        client, headers = face
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                "params": {"pad": "x" * (600 * 1024)}}
        resp = client.post("/api/v1/mcp", headers=headers, json=body)
        assert resp.status_code == 413, resp.status_code
        err = resp.json().get("error") or {}
        assert "TOO_LARGE" in str(err.get("message", "")) or "大小" in str(err.get("message", ""))

    def test_json_depth_over_32_rejected(self, face):
        client, headers = face
        nested = "x"
        for _ in range(40):
            nested = {"a": nested}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                "params": {"deep": nested}}
        resp = client.post("/api/v1/mcp", headers=headers, json=body)
        assert resp.status_code == 400, resp.status_code
        err = resp.json().get("error") or {}
        assert "DEPTH" in str(err.get("message", "")) or "深度" in str(err.get("message", ""))

    def test_small_request_still_works(self, face):
        client, headers = face
        resp = client.post("/api/v1/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert resp.status_code == 200, resp.text
