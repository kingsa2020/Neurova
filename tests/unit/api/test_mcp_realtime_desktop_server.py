# -*- coding: utf-8 -*-
"""受治理 MCP 实时桌面面（`/v1/mcp/desktop-realtime`）契约测试。

红灯锚点（实现前应失败）：`neurova.mcp_realtime_desktop_server` 不存在，实时桌面
能力只能经 REST `/v1/computer/desktop/realtime/*` 驱动，外部编码代理（MCP host）
没有受治理入口。

验收：
- 鉴权：无凭证 fail-closed 401；X-Service-Token / X-API-Key / Bearer JWT 任一成立；
- tools/list：五工具（status 只读 / start / stop / text / review）在册，status 声明
  readOnlyHint，写工具声明 readOnlyHint=False；
- 写面开关 `NEUROVA_MCP_DESKTOP_REALTIME` 默认关：写工具结构化 `capability_disabled`
  点名开关，status 只读仍可用；
- 会话访问：属主本人或同租户 admin；非属主/跨租户/不存在同形拒绝（不泄露存在性）；
- 诚实失败：stream_disabled / provider 不可用 / 无媒体 / 无运行时 / 空文本 / 空评审单；
- 全链：start→status→text→review→stop 经真 MCP 协议 + 本地 WS provider，泵送在
  start 工具返回后继续跑；status 为脱敏读面（无 note 原文/无密钥）；审计可查；
- 请求边界写一次身份通道，会话作用域由凭据租户 + session 参数确定。
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tests.unit.computer_use.test_realtime_provider_ws import _LocalRealtimeServer

_SERVICE_TOKEN = "test-realtime-mcp-service-token"
_JWT_SECRET = "test-realtime-mcp-jwt-secret-0123456789abcdef"
_REALTIME_API_KEY = "sk-test-realtime-mcp-secret-2027"
_NOTE_SECRET = "机密注记 SECRET-R4-MCP-NOTE-2027"
_RISKY_TEXT = "请发送这封邮件，然后永久删除附件 SECRET-R4-MCP-ACTION-2027"

_TOOL_NAMES = {
    "desktop_realtime_status",
    "desktop_realtime_start",
    "desktop_realtime_stop",
    "desktop_realtime_text",
    "desktop_realtime_review",
}
_WRITE_TOOLS = (
    "desktop_realtime_start",
    "desktop_realtime_stop",
    "desktop_realtime_text",
    "desktop_realtime_review",
)

_ALICE = {
    "user_id": "u1", "username": "alice", "role": "user",
    "neuser_id": "u1", "tenant_id": "default",
}
_BOB = {
    "user_id": "u2", "username": "bob", "role": "user",
    "neuser_id": "u2", "tenant_id": "default",
}


@pytest.fixture()
def authEnv(monkeypatch):
    monkeypatch.setenv("NEUROVA_SERVICE_TOKEN", _SERVICE_TOKEN)
    monkeypatch.setenv("NEUROVA_JWT_SECRET", _JWT_SECRET)
    monkeypatch.delenv("NEUROVA_MCP_DESKTOP_REALTIME", raising=False)


@pytest.fixture()
def seededSessions(monkeypatch):
    from neurova.session_manager import get_session_manager

    monkeypatch.setattr(
        get_session_manager(), "list_sessions",
        lambda agent_id="", user_id="": [
            {"session_id": "sess-a1", "user_id": "u1", "agent_id": "ag1"},
            {"session_id": "sess-b2", "user_id": "u2", "agent_id": "ag2"},
        ],
    )


@pytest.fixture(autouse=True)
def _cleanRuntime(monkeypatch, tmp_path):
    from neurova.computer_use import (
        desktop_pause,
        native_hud,
        realtime_host,
        realtime_windows,
    )
    from neurova.core import cancel_token
    from neurova.security import desktop_audit

    for name in (
        "NEUROVA_REALTIME_WS_URL", "NEUROVA_REALTIME_BASE_URL",
        "NEUROVA_REALTIME_MODEL", "NEUROVA_REALTIME_API_KEY",
        "NEUROVA_REALTIME_PROVIDER", "NEUROVA_CU_STREAM",
        "NEUROVA_CU_POLICY_JSON", "NEUROVA_CU_HIT_TEST",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad",
    )
    monkeypatch.setattr(desktop_audit, "_DEFAULT_DB", str(tmp_path / "audit.db"))
    desktop_audit.reset_desktop_audit_store()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_windows.resetRuntimesForTest()
    realtime_host.resetRealtimeHostForTest()
    native_hud.resetNativeHudForTest()
    yield
    desktop_audit.reset_desktop_audit_store()
    realtime_host.resetRealtimeHostForTest()
    realtime_windows.resetRuntimesForTest()
    native_hud.resetNativeHudForTest()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()


@pytest.fixture()
def asgi_app(authEnv, seededSessions):
    from neurova.mcp_realtime_desktop_server import build_realtime_desktop_mcp_asgi

    return build_realtime_desktop_mcp_asgi()


def _client(app, headers):
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 9))
    return httpx.AsyncClient(transport=transport, headers=headers,
                             base_url="http://127.0.0.1:9")


@asynccontextmanager
async def _session(app, headers):
    http_client = _client(app, headers)
    async with streamable_http_client("http://127.0.0.1:9/", http_client=http_client) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()
            yield session, http_client


def _jwtHeaders(monkeypatch, identity):
    from neurova.api.auth import create_access_token

    token = create_access_token({
        "sub": identity["user_id"], "username": identity["username"],
        "role": identity["role"], "tenant_id": identity["tenant_id"],
        "neuser_id": identity["neuser_id"],
    })
    return {"Authorization": "Bearer %s" % token}


async def _callTool(session, name, arguments):
    res = await session.call_tool(name, arguments)
    assert res.content, "工具响应缺 content"
    return json.loads(res.content[0].text)


def _responder(event, conn, server):
    etype = event.get("type")
    if etype == "session.update":
        return [{"type": "session.created", "session": {"id": "mcp-live-sess"}}]
    return None


async def _waitUntil(predicate, timeout=5.0, what="条件"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"等待超时：{what}")


def _serverEventCount(server, etype):
    with server._lock:
        return len([ev for ev in server.events if ev.get("type") == etype])


class TestAuthAndSurface:
    @pytest.mark.asyncio
    async def test_noCredentialsFailClosed401(self, asgi_app):
        async with _client(asgi_app, {}) as http:
            resp = await http.post("/", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert resp.status_code == 401

    @pytest.mark.asyncio
    async def test_getRejected405(self, asgi_app):
        async with _client(asgi_app, {"X-Service-Token": _SERVICE_TOKEN}) as http:
            resp = await http.get("/")
            assert resp.status_code == 405

    @pytest.mark.asyncio
    async def test_serviceTokenAcceptedAndToolsListed(self, asgi_app):
        headers = {"X-Service-Token": _SERVICE_TOKEN}
        async with _session(asgi_app, headers) as (session, _):
            tools = await session.list_tools()
            byName = {t.name: t for t in tools.tools}
            assert _TOOL_NAMES <= set(byName), sorted(byName)
            statusAnn = getattr(byName["desktop_realtime_status"], "annotations", None)
            assert statusAnn is not None and statusAnn.read_only_hint is True
            for name in _WRITE_TOOLS:
                ann = getattr(byName[name], "annotations", None)
                assert ann is not None and ann.read_only_hint is False, name

    @pytest.mark.asyncio
    async def test_jwtBearerAccepted(self, asgi_app, monkeypatch):
        headers = _jwtHeaders(monkeypatch, _ALICE)
        async with _session(asgi_app, headers) as (session, _):
            tools = await session.list_tools()
            assert _TOOL_NAMES <= {t.name for t in tools.tools}

    @pytest.mark.asyncio
    async def test_apiKeyAccepted(self, asgi_app, monkeypatch):
        from neurova.api import api_key_manager as akm

        key = SimpleNamespace(
            user_id="u1", name="mcp-key", agent_id="ag1", key_id="k1",
            tenant_id="default", permissions=[],
        )
        monkeypatch.setattr(
            akm, "get_api_key_manager",
            lambda: SimpleNamespace(validate_key=lambda raw: key if raw == "RAW-MCP-KEY" else None),
        )
        headers = {"X-API-Key": "RAW-MCP-KEY"}
        async with _session(asgi_app, headers) as (session, _):
            tools = await session.list_tools()
            assert _TOOL_NAMES <= {t.name for t in tools.tools}


class TestAppMount:
    def test_mountedBeforeOntologyBody(self):
        from neurova.api.app import create_app

        app = create_app()
        paths = [getattr(r, "path", "") for r in app.router.routes
                 if type(r).__name__ == "Mount" and "mcp" in getattr(r, "path", "")]
        assert "/v1/mcp/desktop-realtime" in paths, paths
        assert paths.index("/v1/mcp/desktop-realtime") < paths.index("/v1/mcp"), paths

    @pytest.mark.asyncio
    async def test_noSlashFormRedirectsToCanonical(self):
        from neurova.api.app import create_app

        app = create_app()
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 9))
        async with httpx.AsyncClient(transport=transport, base_url="http://t",
                                     follow_redirects=False) as http:
            body = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
            r = await http.post("/v1/mcp/desktop-realtime", json=body)
            assert r.status_code == 307, (r.status_code, r.text[:80])
            assert r.headers["location"].endswith("/v1/mcp/desktop-realtime/")
            r2 = await http.post("/v1/mcp/desktop-realtime/", json=body)
            assert r2.status_code == 401

    def test_noSlashRouteExcludedFromOpenapi(self):
        from neurova.api.app import create_app

        app = create_app()
        assert "/v1/mcp/desktop-realtime" not in app.openapi()["paths"]
        routes = [r for r in app.router.routes
                  if getattr(r, "path", "") == "/v1/mcp/desktop-realtime"
                  and type(r).__name__ == "APIRoute"]
        assert routes and all(getattr(r, "include_in_schema", True) is False for r in routes)


class TestWriteSwitch:
    @pytest.mark.asyncio
    async def test_writeToolsDefaultDisabledHonest(self, asgi_app, monkeypatch):
        headers = _jwtHeaders(monkeypatch, _ALICE)
        async with _session(asgi_app, headers) as (session, _):
            status = await _callTool(session, "desktop_realtime_status", {"session_id": "sess-a1"})
            assert status["ok"] is True
            assert status["write_enabled"] is False
            for name, args in (
                ("desktop_realtime_start", {"session_id": "sess-a1", "enable_audio": False,
                                            "enable_frames": False, "text": "x"}),
                ("desktop_realtime_stop", {"session_id": "sess-a1"}),
                ("desktop_realtime_text", {"session_id": "sess-a1", "text": "x"}),
                ("desktop_realtime_review", {"session_id": "sess-a1", "review_id": "r1"}),
            ):
                payload = await _callTool(session, name, args)
                assert payload["ok"] is False and payload["rejected"] is True, name
                assert payload["code"] == "capability_disabled", (name, payload)
                assert "NEUROVA_MCP_DESKTOP_REALTIME" in payload["detail"], name
        from neurova.computer_use import realtime_host
        from neurova.computer_use.scoped_state import SessionScope

        assert realtime_host.activeRealtimeForScope(SessionScope("default", "sess-a1")) is None

    @pytest.mark.asyncio
    async def test_switchEnabledPassesToParamValidation(self, asgi_app, monkeypatch):
        monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
        headers = _jwtHeaders(monkeypatch, _ALICE)
        async with _session(asgi_app, headers) as (session, _):
            status = await _callTool(session, "desktop_realtime_status", {"session_id": "sess-a1"})
            assert status["ok"] is True and status["write_enabled"] is True
            payload = await _callTool(session, "desktop_realtime_start", {
                "session_id": "sess-a1", "enable_audio": False, "enable_frames": False,
            })
            assert payload["ok"] is False and payload["rejected"] is True
            assert payload["code"] == "missing_params"
            assert payload["reason"] == "no_media_requested"


class TestSessionAccessControl:
    @pytest.mark.asyncio
    async def test_nonOwnerAndUnknownSameRejection(self, asgi_app, monkeypatch):
        monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
        headers = _jwtHeaders(monkeypatch, _BOB)
        async with _session(asgi_app, headers) as (session, _):
            unknown = await _callTool(session, "desktop_realtime_status",
                                      {"session_id": "nope"})
            denied = await _callTool(session, "desktop_realtime_status",
                                     {"session_id": "sess-a1"})
            assert unknown["ok"] is False and denied["ok"] is False
            assert unknown["code"] == denied["code"] == "session_access_denied"
            assert unknown["detail"] == denied["detail"]
            for name, args in (
                ("desktop_realtime_start", {"session_id": "sess-a1", "enable_audio": False,
                                            "enable_frames": False, "text": "x"}),
                ("desktop_realtime_stop", {"session_id": "sess-a1"}),
                ("desktop_realtime_text", {"session_id": "sess-a1", "text": "x"}),
                ("desktop_realtime_review", {"session_id": "sess-a1", "review_id": "r1"}),
            ):
                payload = await _callTool(session, name, args)
                assert payload["code"] == "session_access_denied", (name, payload)
                assert payload["detail"] == unknown["detail"], name

    @pytest.mark.asyncio
    async def test_crossTenantAdminDeniedSameShape(self, asgi_app, monkeypatch):
        from neurova.auth import user_group_model

        monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
        tenants = {"u1": "tenant-a", "u2": "tenant-a"}
        monkeypatch.setattr(
            user_group_model, "resolveDepartmentByUserId",
            lambda userId: {"tenant_id": tenants.get(str(userId), "default")},
        )
        otherAdmin = dict(_ALICE, user_id="root", username="root", role="admin",
                          tenant_id="tenant-b")
        headers = _jwtHeaders(monkeypatch, otherAdmin)
        async with _session(asgi_app, headers) as (session, _):
            unknown = await _callTool(session, "desktop_realtime_status",
                                      {"session_id": "nope"})
            cross = await _callTool(session, "desktop_realtime_status",
                                    {"session_id": "sess-a1"})
            assert cross["ok"] is False
            assert cross["code"] == unknown["code"] == "session_access_denied"
            assert cross["detail"] == unknown["detail"]
        sameTenantAdmin = dict(_ALICE, user_id="root", username="root", role="admin",
                               tenant_id="tenant-a")
        headers = _jwtHeaders(monkeypatch, sameTenantAdmin)
        async with _session(asgi_app, headers) as (session, _):
            allowed = await _callTool(session, "desktop_realtime_status",
                                      {"session_id": "sess-a1"})
            assert allowed["ok"] is True

    @pytest.mark.asyncio
    async def test_ownerAllowedAndEmptySessionIdRejected(self, asgi_app, monkeypatch):
        headers = _jwtHeaders(monkeypatch, _ALICE)
        async with _session(asgi_app, headers) as (session, _):
            own = await _callTool(session, "desktop_realtime_status",
                                  {"session_id": "sess-a1"})
            assert own["ok"] is True and own["active"] is False
            empty = await _callTool(session, "desktop_realtime_status", {"session_id": "  "})
            assert empty["ok"] is False and empty["code"] == "missing_params"


class TestHonestFailures:
    @pytest.mark.asyncio
    async def test_streamDisabledHonest(self, asgi_app, monkeypatch):
        server = _LocalRealtimeServer(responder=_responder).start()
        try:
            monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
            monkeypatch.setenv("NEUROVA_CU_STREAM", "off")
            monkeypatch.setenv("NEUROVA_REALTIME_WS_URL",
                               "ws://127.0.0.1:%d/realtime" % server.port)
            monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "fake-rt-model")
            monkeypatch.setenv("NEUROVA_REALTIME_API_KEY", _REALTIME_API_KEY)
            headers = _jwtHeaders(monkeypatch, _ALICE)
            async with _session(asgi_app, headers) as (session, _):
                payload = await _callTool(session, "desktop_realtime_start", {
                    "session_id": "sess-a1", "enable_audio": False,
                    "enable_frames": False, "text": "开始",
                })
            assert payload["ok"] is False and payload["rejected"] is True
            assert payload["code"] == "unsupported_method"
            assert payload["reason"] == "stream_disabled"
            assert "NEUROVA_CU_STREAM" in payload["detail"]
            assert _REALTIME_API_KEY not in json.dumps(payload, ensure_ascii=False)
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def test_providerUnavailableHonest(self, asgi_app, monkeypatch):
        from neurova.computer_use import realtime_host as rh

        monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
        monkeypatch.setattr(rh, "resolveRealtimeProviderConfig", lambda **kw: {
            "found": True, "transport": "webrtc", "protocol": "openai-live",
            "provider": "opencode", "model": "gpt-live-1",
            "live_base_url": "https://example.invalid/v1",
            "api_key": "oc_secret_hidden_2027", "has_api_key": True,
        })
        headers = _jwtHeaders(monkeypatch, _ALICE)
        async with _session(asgi_app, headers) as (session, _):
            payload = await _callTool(session, "desktop_realtime_start", {
                "session_id": "sess-a1", "enable_audio": False, "text": "x",
            })
        assert payload["ok"] is False and payload["rejected"] is True
        assert payload["code"] == "realtime_provider_unavailable"
        assert payload["reason"] == "webrtc_transport_not_implemented"
        assert "oc_secret_hidden_2027" not in json.dumps(payload, ensure_ascii=False)

    @pytest.mark.asyncio
    async def test_textWithoutRuntimeAndReviewEmpty(self, asgi_app, monkeypatch):
        monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
        headers = _jwtHeaders(monkeypatch, _ALICE)
        async with _session(asgi_app, headers) as (session, _):
            text = await _callTool(session, "desktop_realtime_text",
                                   {"session_id": "sess-a1", "text": "你好"})
            assert text["ok"] is False
            assert text["code"] == "realtime_not_active"
            review = await _callTool(session, "desktop_realtime_review",
                                     {"session_id": "sess-a1", "review_id": "  "})
            assert review["ok"] is False and review["code"] == "missing_params"
            assert review["reason"] == "empty_review_id"
            noReview = await _callTool(session, "desktop_realtime_review",
                                       {"session_id": "sess-a1", "review_id": "nope"})
            assert noReview["ok"] is False and noReview["code"] == "realtime_not_active"

    @pytest.mark.asyncio
    async def test_oversizedParamsRejected(self, asgi_app, monkeypatch):
        from neurova.mcp_agent_tools_server import MAX_QUERY_CHARS

        monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
        headers = _jwtHeaders(monkeypatch, _ALICE)
        huge = "x" * (MAX_QUERY_CHARS + 1)
        async with _session(asgi_app, headers) as (session, _):
            text = await _callTool(session, "desktop_realtime_text",
                                   {"session_id": "sess-a1", "text": huge})
            assert text["ok"] is False and text["code"] == "missing_params"
            assert "过长" in text["detail"]
            start = await _callTool(session, "desktop_realtime_start", {
                "session_id": "sess-a1", "enable_audio": False,
                "enable_frames": False, "text": huge,
            })
            assert start["ok"] is False and start["code"] == "missing_params"
            assert "过长" in start["detail"]
            longSid = await _callTool(session, "desktop_realtime_status",
                                      {"session_id": "s" * 200})
            assert longSid["ok"] is False and longSid["code"] == "missing_params"


class TestFullChain:
    @pytest.mark.asyncio
    async def test_start_status_text_review_stop_over_mcp_protocol(self, asgi_app, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_windows as rw
        from neurova.computer_use.scoped_state import SessionScope
        from neurova.security import desktop_audit

        server = _LocalRealtimeServer(responder=_responder).start()
        try:
            monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
            monkeypatch.setenv("NEUROVA_CU_STREAM", "on")
            monkeypatch.setenv("NEUROVA_REALTIME_WS_URL",
                               "ws://127.0.0.1:%d/realtime" % server.port)
            monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "fake-rt-model")
            monkeypatch.setenv("NEUROVA_REALTIME_API_KEY", _REALTIME_API_KEY)
            headers = _jwtHeaders(monkeypatch, _ALICE)
            responses = []
            async with _session(asgi_app, headers) as (session, _):
                start = await _callTool(session, "desktop_realtime_start", {
                    "session_id": "sess-a1", "enable_audio": False,
                    "enable_frames": False, "text": "打开记事本",
                })
                responses.append(json.dumps(start, ensure_ascii=False))
                assert start["ok"] is True, start
                assert start["state"] == "active"
                assert start["already_active"] is False
                assert start["write_enabled"] is True
                assert start["lane"]["available"] is True
                assert _REALTIME_API_KEY not in responses[-1]
                scope = SessionScope("default", "sess-a1")
                entry = rh.getRealtimeEntry(scope)
                assert entry is not None
                assert rw.getActiveRuntime("default", "sess-a1") is entry.runtime

                await asyncio.to_thread(
                    server.waitFor,
                    lambda ev: ev.get("type") == "session.update", 5.0,
                )
                await asyncio.to_thread(
                    server.waitFor,
                    lambda ev: ev.get("type") == "conversation.item.create", 5.0,
                )

                # 泵送在 start 工具返回后继续跑：服务端推 overlay note → 会话消费 → 状态更新
                server.push({"type": "computer.overlay", "command": {
                    "action": "note",
                    "note": {"text": _NOTE_SECRET, "x": 3, "y": 4, "color": "#ff0000"},
                }})

                async def statusOk():
                    payload = await _callTool(session, "desktop_realtime_status",
                                              {"session_id": "sess-a1"})
                    responses.append(json.dumps(payload, ensure_ascii=False))
                    return payload

                async def waitOverlay():
                    deadline = time.monotonic() + 5.0
                    last = None
                    while time.monotonic() < deadline:
                        last = await statusOk()
                        if last.get("ok") and (last.get("overlay") or {}).get("notes", 0) >= 1:
                            return last
                        await asyncio.sleep(0.02)
                    raise AssertionError(f"等待 overlay 超时：{last}")

                status = await waitOverlay()
                assert status["active"] is True
                assert status["state"] == "active"
                assert status["lane"]["available"] is True
                assert isinstance(status.get("capability"), dict)
                assert status["overlay"]["notes"] == 1
                assert status["overlay"]["note_digests"][0]["text_len"] == len(_NOTE_SECRET)
                assert _NOTE_SECRET not in json.dumps(status, ensure_ascii=False)
                assert isinstance(status.get("hud"), dict)
                assert "evaluated" in status["safety"]
                assert "pending_reviews" in status["safety"]
                assert _REALTIME_API_KEY not in json.dumps(status, ensure_ascii=False)

                # 风险动作（发送/永久删除）→ review_required 停人工批准，不豁免
                server.push({
                    "type": "response.function_call_arguments.done",
                    "call_id": "call-r4-1",
                    "name": "computer_type",
                    "arguments": json.dumps({"text": _RISKY_TEXT}, ensure_ascii=False),
                })

                async def waitReview():
                    deadline = time.monotonic() + 5.0
                    last = None
                    while time.monotonic() < deadline:
                        last = await statusOk()
                        pending = (last.get("safety") or {}).get("pending_reviews") or []
                        if pending:
                            return last, pending
                        await asyncio.sleep(0.02)
                    raise AssertionError(f"等待 review_required 超时：{last}")

                status, pending = await waitReview()
                assert status["safety"]["review_required"] >= 1
                reviewId = pending[0]["review_id"]
                assert pending[0]["tool"] == "computer_type"
                assert _RISKY_TEXT not in json.dumps(status, ensure_ascii=False)

                unknown = await _callTool(session, "desktop_realtime_review", {
                    "session_id": "sess-a1", "review_id": "unknown-review-id",
                })
                responses.append(json.dumps(unknown, ensure_ascii=False))
                assert unknown["ok"] is False and unknown["rejected"] is True
                assert unknown["code"] == "review_expired_or_unknown"

                review = await _callTool(session, "desktop_realtime_review", {
                    "session_id": "sess-a1", "review_id": reviewId,
                })
                responses.append(json.dumps(review, ensure_ascii=False))
                assert review["ok"] is True and review["approved"] is True
                assert review["approver"] == "u1"
                assert review["review_id"] == reviewId

                afterReview = await statusOk()
                assert (afterReview.get("safety") or {}).get("pending_reviews") == []
                assert afterReview["safety"]["auto_review"]["approved"] >= 1

                # 文字指令：空文本 400 同义；正常文本进 WS 协议
                empty = await _callTool(session, "desktop_realtime_text",
                                        {"session_id": "sess-a1", "text": "   "})
                responses.append(json.dumps(empty, ensure_ascii=False))
                assert empty["ok"] is False and empty["code"] == "missing_params"
                assert empty["reason"] == "empty_text"
                before = _serverEventCount(server, "conversation.item.create")
                text = await _callTool(session, "desktop_realtime_text",
                                       {"session_id": "sess-a1", "text": "输入 hello"})
                responses.append(json.dumps(text, ensure_ascii=False))
                assert text["ok"] is True
                assert text["outcome"]["provider_ok"] is True
                await _waitUntil(
                    lambda: _serverEventCount(server, "conversation.item.create") > before,
                    5.0, "第二次 conversation.item.create 送达",
                )

                # clear_all 后 overlay 摘要为空且 revision 递增
                server.push({"type": "computer.overlay", "command": {"action": "clear_all"}})

                async def waitCleared():
                    deadline = time.monotonic() + 5.0
                    last = None
                    while time.monotonic() < deadline:
                        last = await statusOk()
                        if (last.get("overlay") or {}).get("notes", 0) == 0 and \
                                (last.get("overlay") or {}).get("revision", 0) >= 2:
                            return last
                        await asyncio.sleep(0.02)
                    raise AssertionError(f"等待 overlay clear 超时：{last}")

                cleared = await waitCleared()
                assert cleared["overlay"]["marks"] == 0
                assert cleared["overlay"]["summary"] == "" or "清除" in cleared["overlay"]["summary"]

                stop = await _callTool(session, "desktop_realtime_stop",
                                       {"session_id": "sess-a1"})
                responses.append(json.dumps(stop, ensure_ascii=False))
                assert stop["ok"] is True and stop["stopped"] is True
                assert stop["state"] == "stopped"
                assert _REALTIME_API_KEY not in responses[-1]

                await _waitUntil(lambda: entry.pumpTask.done(), 5.0, "pumpTask 退出")
                assert rh.getRealtimeEntry(scope) is None
                assert rw.getActiveRuntime("default", "sess-a1") is None

                again = await _callTool(session, "desktop_realtime_stop",
                                        {"session_id": "sess-a1"})
                assert again["ok"] is True and again["stopped"] is False
                assert again["reason"] == "realtime_not_active"
                afterStop = await statusOk()
                assert afterStop["active"] is False and afterStop["state"] == "inactive"

            store = desktop_audit.get_desktop_audit_store()
            rows = store.query_actions(tool="realtime_mcp", session="sess-a1")
            actions = {json.loads(row["evidence"] or "{}").get("action") for row in rows}
            assert {"start", "text", "review", "stop"} <= actions, actions
            dump = json.dumps(rows, ensure_ascii=False)
            assert _REALTIME_API_KEY not in dump
            assert _NOTE_SECRET not in dump
            assert _RISKY_TEXT not in dump
            allResponses = "\n".join(responses)
            assert _REALTIME_API_KEY not in allResponses
            assert _NOTE_SECRET not in allResponses
            assert _RISKY_TEXT not in allResponses
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def test_pumpSurvivesAfterStartToolCall(self, asgi_app, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use.scoped_state import SessionScope

        server = _LocalRealtimeServer(responder=_responder).start()
        try:
            monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
            monkeypatch.setenv("NEUROVA_CU_STREAM", "on")
            monkeypatch.setenv("NEUROVA_REALTIME_WS_URL",
                               "ws://127.0.0.1:%d/realtime" % server.port)
            monkeypatch.setenv("NEUROVA_REALTIME_MODEL", "fake-rt-model")
            monkeypatch.setenv("NEUROVA_REALTIME_API_KEY", _REALTIME_API_KEY)
            headers = _jwtHeaders(monkeypatch, _ALICE)
            async with _session(asgi_app, headers) as (session, _):
                start = await _callTool(session, "desktop_realtime_start", {
                    "session_id": "sess-a1", "enable_audio": False,
                    "enable_frames": False, "text": "开始",
                })
                assert start["ok"] is True
                scope = SessionScope("default", "sess-a1")
                entry = rh.getRealtimeEntry(scope)
                assert entry is not None and not entry.pumpTask.done()
                await asyncio.to_thread(
                    server.waitFor, lambda ev: ev.get("type") == "session.update", 5.0,
                )
                server.push({"type": "computer.overlay", "command": {
                    "action": "mark", "shape": "point",
                    "coords": {"x": 1, "y": 2}, "label": "这里",
                }})
                deadline = time.monotonic() + 5.0
                last = None
                while time.monotonic() < deadline:
                    last = await _callTool(session, "desktop_realtime_status",
                                           {"session_id": "sess-a1"})
                    if (last.get("overlay") or {}).get("marks", 0) >= 1:
                        break
                    await asyncio.sleep(0.02)
                assert (last.get("overlay") or {}).get("marks") == 1, last
                stop = await _callTool(session, "desktop_realtime_stop",
                                       {"session_id": "sess-a1"})
                assert stop["stopped"] is True
                await _waitUntil(lambda: entry.pumpTask.done(), 5.0, "pumpTask 退出")
                assert rh.getRealtimeEntry(scope) is None
        finally:
            server.stop()


class TestIdentityAndScopeBoundary:
    @pytest.mark.asyncio
    async def test_toolCallWritesIdentityAndUsesCredentialTenant(self, asgi_app, monkeypatch):
        from neurova.auth import user_group_model
        from neurova.computer_use import realtime_host as rh
        from neurova.core.identity_context import get_request_user_id

        monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
        monkeypatch.setattr(
            user_group_model, "resolveDepartmentByUserId",
            lambda userId: {"tenant_id": "dept_z"},
        )
        captured = {}

        def fakeSubmit(scope, text, *, source="rest"):
            captured["scope"] = scope
            captured["identity"] = get_request_user_id()
            captured["source"] = source
            captured["text_chars"] = len(str(text or ""))
            return {"ok": False, "code": "realtime_not_active",
                    "reason": "realtime_not_active"}

        monkeypatch.setattr(rh, "submitRealtimeText", fakeSubmit)
        identity = dict(_ALICE, tenant_id="dept_z")
        headers = _jwtHeaders(monkeypatch, identity)
        async with _session(asgi_app, headers) as (session, _):
            payload = await _callTool(session, "desktop_realtime_text",
                                      {"session_id": "sess-a1", "text": "你好"})
        assert payload["ok"] is False and payload["code"] == "realtime_not_active"
        assert captured["identity"] == "u1"
        assert captured["scope"].tenantId == "dept_z"
        assert captured["scope"].sessionKey == "sess-a1"
        assert captured["source"] == "mcp"
        assert captured["text_chars"] == 2


class TestBoundedOutput:
    @pytest.mark.asyncio
    async def test_longLaneFieldsClippedWithTrace(self, asgi_app, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.mcp_agent_tools_server import MAX_TEXT_CHARS

        monkeypatch.setenv("NEUROVA_MCP_DESKTOP_REALTIME", "on")
        monkeypatch.setattr(rh, "startRealtimeForSession", lambda scope, **kw: {
            "ok": True, "already_active": False, "code": "", "reason": "",
            "audio_enabled": False, "frames_enabled": False,
            "lane": {"available": True, "reason": "r" * (MAX_TEXT_CHARS + 500)},
            "status": {"session": {"state": "active", "reason": "",
                                   "overlay": {"marks": [], "notes": [], "revision": 0,
                                               "summary": "", "coordinate_space": "frame_px"}},
                       "runtime": {}, "frames": None, "audio": None,
                       "media_policy": {}, "scope": {}},
            "hud": {"enabled": False, "running": False},
            "provider_network": {},
        })
        headers = _jwtHeaders(monkeypatch, _ALICE)
        async with _session(asgi_app, headers) as (session, _):
            payload = await _callTool(session, "desktop_realtime_start", {
                "session_id": "sess-a1", "enable_audio": False,
                "enable_frames": True,
            })
        assert payload["ok"] is True
        reason = payload["lane"]["reason"]
        assert "已截断" in reason
        assert len(reason) < MAX_TEXT_CHARS + 100
