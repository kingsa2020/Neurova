# -*- coding: utf-8 -*-
"""F-51 残余 4 项回归：市场已安装读面按可访问 Agent 收口、未落盘会话 stop/steer 属主收口、
OTel 状态异常诚实 5xx、create_app 拒绝已退役的 enable_memory/enable_channels kwargs。

根因：
- `marketplace.get_installed_skills` 直接返回全局 `importer.list_installed()`，所有登录用户
  看到全服已安装技能 ID/版本；`/skills` 与 `/skills/{id}` 的 `installed` 标志同源同病；
- `console_chat_controls.stopChat/steerChat` 在 `find_session` 返回 None（新会话首轮未落盘）
  时跳过归属校验，知道 session_id 的其他用户可取消/插话他人未落盘会话；
- `neurflow_api.otel_status` 宽 `except Exception` 把投影账目读取故障折成 `code=0` 成功壳；
- `app.create_app(**kwargs)` 静默吞掉 `enable_memory=False, enable_channels=False` 等参数，
  全仓 40 处脚本/测试调用面误以为功能开关生效。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import types

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from tests.auth_headers import overrideIdentity


def _seedAgentMarketSkill(tmp_path, agentId: str, skillId: str, version: str = "1.0.0") -> None:
    """把一只 source=marketplace 的技能装进指定 Agent 的技能库（真 SkillService 链路）。"""
    from neurova.skills.library_service import agentLibrary

    pkg = tmp_path / f"pkg-{skillId}"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "manifest.json").write_text(
        json.dumps(
            {
                "id": skillId,
                "name": skillId,
                "version": version,
                "description": "installed from marketplace",
                "source": "marketplace",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    result = agentLibrary(agentId).install_skill(str(pkg), skill_id=skillId)
    assert result.get("success"), f"夹具安装 {agentId}/{skillId} 失败: {result}"


def testMarketplaceInstalledFiltersByAccessibleAgents(tmp_path, monkeypatch):
    from neurova.api import agent_access
    from neurova.api.endpoints import marketplace
    from neurova.core import agent_workspaces
    from neurova.skills import market_importer

    _seedAgentMarketSkill(tmp_path, "agent-alice", "skill-alice", "1.1.0")
    _seedAgentMarketSkill(tmp_path, "agent-bob", "skill-bob", "2.2.0")

    owners = {"agent-alice": "u1", "agent-bob": "u2"}
    monkeypatch.setattr(agent_workspaces, "discover_agent_ids", lambda: ["agent-alice", "agent-bob"])
    monkeypatch.setattr(agent_access, "agentOwnerById", lambda aid: owners.get(aid))

    fake = market_importer.MarketImporter(skills_dir=tmp_path / "market-cache")
    fake._installed.update({"skill-alice": "1.1.0", "skill-bob": "2.2.0"})
    monkeypatch.setattr(marketplace, "get_market_importer", lambda: fake)

    app = FastAPI()
    app.include_router(marketplace.router, prefix="/api/v1/marketplace")
    client = TestClient(app)

    try:
        overrideIdentity(app, {"user_id": "u1", "username": "alice", "role": "user"})
        resp = client.get("/api/v1/marketplace/installed")
        assert resp.status_code == 200, resp.text
        ids = {row["skill_id"] for row in resp.json()}
        assert ids == {"skill-alice"}, f"普通用户看到了他人 Agent 的已安装技能: {ids}"

        overrideIdentity(app, {"user_id": "u2", "username": "bob", "role": "user"})
        resp2 = client.get("/api/v1/marketplace/installed")
        assert {row["skill_id"] for row in resp2.json()} == {"skill-bob"}

        overrideIdentity(app, {"user_id": "root", "username": "root", "role": "admin"})
        resp3 = client.get("/api/v1/marketplace/installed")
        assert {row["skill_id"] for row in resp3.json()} == {"skill-alice", "skill-bob"}, (
            "管理员应可见全量 Agent 上市场安装的技能"
        )

        overrideIdentity(app, {"user_id": "u3", "username": "carol", "role": "user"})
        resp4 = client.get("/api/v1/marketplace/installed")
        assert resp4.status_code == 200
        assert resp4.json() == [], "没有可访问 Agent 的登录用户不应看到全服安装账"
    finally:
        pass


def testMarketplaceSkillListInstalledFlagIsScoped(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_MARKET_CATALOG", str(tmp_path / "catalog.json"))
    from neurova.api import agent_access
    from neurova.api.endpoints import marketplace
    from neurova.core import agent_workspaces
    from neurova.skills import market_importer
    from neurova.skills.market_store import get_market_store, reset_market_store

    reset_market_store()
    try:
        _seedAgentMarketSkill(tmp_path, "agent-alice", "skill-alice", "1.1.0")
        _seedAgentMarketSkill(tmp_path, "agent-bob", "skill-bob", "2.2.0")

        store = get_market_store()
        for sid in ("skill-alice", "skill-bob"):
            store.create(
                {
                    "skill_id": sid,
                    "name": sid,
                    "version": "1.0.0",
                    "description": "d",
                    "author": "tester",
                    "category": "general",
                    "tags": [],
                    "downloads": 0,
                    "rating": 0.0,
                    "download_url": "",
                    "source": "local",
                }
            )

        owners = {"agent-alice": "u1", "agent-bob": "u2"}
        monkeypatch.setattr(agent_workspaces, "discover_agent_ids", lambda: ["agent-alice", "agent-bob"])
        monkeypatch.setattr(agent_access, "agentOwnerById", lambda aid: owners.get(aid))

        fake = market_importer.MarketImporter(skills_dir=tmp_path / "market-cache")
        fake._installed.update({"skill-alice": "1.1.0", "skill-bob": "2.2.0"})
        monkeypatch.setattr(marketplace, "get_market_importer", lambda: fake)

        app = FastAPI()
        app.include_router(marketplace.router, prefix="/api/v1/marketplace")
        client = TestClient(app)
        overrideIdentity(app, {"user_id": "u1", "username": "alice", "role": "user"})
        rows = {row["skill_id"]: row for row in client.get("/api/v1/marketplace/skills").json()}
        assert rows["skill-alice"]["installed"] is True
        assert rows["skill-bob"]["installed"] is False, "市场列表把他人 Agent 已装技能标成本人已装"
        detail = client.get("/api/v1/marketplace/skills/skill-bob")
        assert detail.status_code == 200, detail.text
        assert detail.json()["installed"] is False
    finally:
        reset_market_store()


def testUnpersistedForeignStopAndSteerDeniedOwnerAllowed(tmp_path, monkeypatch):
    from neurova.api.endpoints import console as console_module
    from neurova.core import agent_run_store as ars
    from neurova.core.steer_queue import get_steer_queue, reset_steer_queue
    from neurova.core.task_tracker import get_task_tracker, reset_task_tracker

    monkeypatch.setenv("NEUROVA_RUN_STORE_DB", str(tmp_path / "runs.db"))
    monkeypatch.setenv("NEUROVA_RUN_GATE", "on")
    ars.reset_agent_run_store()
    store = ars.AgentRunStore(tmp_path / "runs.db")
    monkeypatch.setattr(ars, "_store", store)

    class _EmptyRepo:
        def find_session(self, session_id):
            return None

    monkeypatch.setattr(console_module, "get_session_repository", lambda: _EmptyRepo())

    store.intake("sess-new-1", "alice", "default", "你好")
    store.claim_next("sess-new-1", owner="worker-1")

    alice = {"user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice"}
    bob = {"user_id": "bob", "username": "bob", "role": "user", "neuser_id": "bob"}
    request = types.SimpleNamespace()

    async def scenario():
        async def work():
            await asyncio.sleep(30)

        task = asyncio.create_task(work())
        get_task_tracker().register_async_task("sess-new-1", task, kind="chat")
        try:
            with pytest.raises(HTTPException) as stopExc:
                await console_module.post_console_chat_stop(
                    session_id="sess-new-1", request=request, current_user=bob
                )
            assert stopExc.value.status_code == 403
            assert not task.done(), "越权 stop 取消了他人尚未落盘的新会话任务"

            with pytest.raises(HTTPException) as steerExc:
                await console_module.post_console_chat_steer(
                    body={"session_id": "sess-new-1", "message": "注入"},
                    request=request,
                    current_user=bob,
                )
            assert steerExc.value.status_code == 403
            assert get_steer_queue().pending("sess-new-1") == 0

            queued = await console_module.post_console_chat_steer(
                body={"session_id": "sess-new-1", "message": "补充要求"},
                request=request,
                current_user=alice,
            )
            assert queued["data"]["queued"] is True
            stopped = await console_module.post_console_chat_stop(
                session_id="sess-new-1", request=request, current_user=alice
            )
            assert stopped["data"]["stopped"] is True
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    try:
        asyncio.run(scenario())
    finally:
        reset_task_tracker()
        reset_steer_queue()
        ars.reset_agent_run_store()


def testSteerUnknownUnpersistedSessionIsRejected(tmp_path, monkeypatch):
    from neurova.api.endpoints import console as console_module
    from neurova.core import agent_run_store as ars
    from neurova.core.steer_queue import get_steer_queue, reset_steer_queue

    monkeypatch.setenv("NEUROVA_RUN_STORE_DB", str(tmp_path / "runs.db"))
    monkeypatch.setenv("NEUROVA_RUN_GATE", "on")
    ars.reset_agent_run_store()
    ars.AgentRunStore(tmp_path / "runs.db")

    class _EmptyRepo:
        def find_session(self, session_id):
            return None

    monkeypatch.setattr(console_module, "get_session_repository", lambda: _EmptyRepo())
    alice = {"user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice"}

    try:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                console_module.post_console_chat_steer(
                    body={"session_id": "no-such-unpersisted", "message": "x"},
                    request=types.SimpleNamespace(),
                    current_user=alice,
                )
            )
        assert exc.value.status_code in (403, 404), (
            "对既无落盘也无运行属主的会话插话不应入队（旧行为 200 任意 session_id 堆积队列）"
        )
        assert get_steer_queue().pending("no-such-unpersisted") == 0
    finally:
        reset_steer_queue()
        ars.reset_agent_run_store()


def testUnpersistedSessionOwnerCanBeResolvedFromTaskTracker(tmp_path, monkeypatch):
    from neurova.api.endpoints import console as console_module
    from neurova.core import agent_run_store as ars
    from neurova.core.task_tracker import get_task_tracker, reset_task_tracker

    monkeypatch.setenv("NEUROVA_RUN_STORE_DB", str(tmp_path / "runs.db"))
    monkeypatch.setenv("NEUROVA_RUN_GATE", "off")
    ars.reset_agent_run_store()

    class _EmptyRepo:
        def find_session(self, session_id):
            return None

    monkeypatch.setattr(console_module, "get_session_repository", lambda: _EmptyRepo())
    alice = {"user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice"}
    bob = {"user_id": "bob", "username": "bob", "role": "user", "neuser_id": "bob"}

    async def scenario():
        async def work():
            await asyncio.sleep(30)

        task = asyncio.create_task(work())
        entry = get_task_tracker().register_async_task(
            "sess-gate-off", task, kind="chat", user_id="alice"
        )
        try:
            assert entry.get("user_id") == "alice"
            assert get_task_tracker().session_owner("sess-gate-off") == "alice"
            with pytest.raises(HTTPException) as stopExc:
                await console_module.post_console_chat_stop(
                    session_id="sess-gate-off",
                    request=types.SimpleNamespace(),
                    current_user=bob,
                )
            assert stopExc.value.status_code == 403
            assert not task.done()
            stopped = await console_module.post_console_chat_stop(
                session_id="sess-gate-off",
                request=types.SimpleNamespace(),
                current_user=alice,
            )
            assert stopped["data"]["stopped"] is True
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    try:
        asyncio.run(scenario())
    finally:
        reset_task_tracker()
        ars.reset_agent_run_store()


def testPendingBoundaryOwnerBlocksForeignStopAndSteer(monkeypatch):
    """首个 SSE 帧先于台账 intake 发出：请求边界暂存的属主必须兜住首轮窗口。"""
    from neurova.api.endpoints import console as console_module
    from neurova.api.endpoints import console_chat_controls as controls
    from neurova.core import agent_run_store as ars
    from neurova.core.steer_queue import get_steer_queue, reset_steer_queue

    controls.resetPendingSessionOwners()
    ars.reset_agent_run_store()
    monkeypatch.setenv("NEUROVA_RUN_GATE", "off")

    class _EmptyRepo:
        def find_session(self, session_id):
            return None

    monkeypatch.setattr(console_module, "get_session_repository", lambda: _EmptyRepo())
    alice = {"user_id": "alice", "username": "alice", "role": "user", "neuser_id": "alice"}
    bob = {"user_id": "bob", "username": "bob", "role": "user", "neuser_id": "bob"}
    request = types.SimpleNamespace()

    try:
        controls.rememberPendingSessionOwner("sess-boundary", "alice")
        # 后来者用已知 session_id 不能抢占首个属主
        controls.rememberPendingSessionOwner("sess-boundary", "bob")
        assert controls.pendingSessionOwner("sess-boundary") == "alice"

        with pytest.raises(HTTPException) as stopExc:
            asyncio.run(
                console_module.post_console_chat_stop(
                    session_id="sess-boundary", request=request, current_user=bob
                )
            )
        assert stopExc.value.status_code == 403
        with pytest.raises(HTTPException) as steerExc:
            asyncio.run(
                console_module.post_console_chat_steer(
                    body={"session_id": "sess-boundary", "message": "注入"},
                    request=request,
                    current_user=bob,
                )
            )
        assert steerExc.value.status_code == 403
        assert get_steer_queue().pending("sess-boundary") == 0

        queued = asyncio.run(
            console_module.post_console_chat_steer(
                body={"session_id": "sess-boundary", "message": "本人插话"},
                request=request,
                current_user=alice,
            )
        )
        assert queued["data"]["queued"] is True
        stopped = asyncio.run(
            console_module.post_console_chat_stop(
                session_id="sess-boundary", request=request, current_user=alice
            )
        )
        assert stopped["data"]["stopped"] is False
    finally:
        controls.resetPendingSessionOwners()
        reset_steer_queue()
        ars.reset_agent_run_store()


def testOtelStatusFailureIsHonestNotSuccess(monkeypatch):
    from fastapi.testclient import TestClient

    from neurova.api.endpoints import neurflow_api
    from neurova.core import otel_bridge

    def boom():
        raise RuntimeError("otel stats boom")

    monkeypatch.setattr(otel_bridge, "bridge_stats", boom)

    with pytest.raises(HTTPException) as exc:
        neurflow_api.otel_status()
    assert exc.value.status_code >= 500
    assert "otel stats boom" in str(exc.value.detail)

    app = FastAPI()
    app.include_router(neurflow_api.router, prefix="/api/v1/neurflow")
    overrideIdentity(app, {"user_id": "root", "username": "root", "role": "admin"})
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/api/v1/neurflow/otel/status")
    assert resp.status_code >= 500, f"状态查询异常仍回 {resp.status_code}: {resp.text[:160]}"
    assert resp.json().get("code") != 0
    assert "otel stats boom" in resp.text


def testCreateAppRejectsRetiredFeatureFlags(monkeypatch):
    from neurova.api import app as app_module

    monkeypatch.setattr(app_module, "_app_instance", object())
    sig = inspect.signature(app_module.create_app)
    assert not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()), (
        "create_app 仍用 **kwargs 静默吞参数——enable_memory/enable_channels 从未被读取"
    )
    assert "enable_memory" not in sig.parameters and "enable_channels" not in sig.parameters
    with pytest.raises(TypeError):
        app_module.create_app(enable_memory=False, enable_channels=False)
    with pytest.raises(TypeError):
        app_module.create_app(unexpectedFlag=True)

    runSig = inspect.signature(app_module.run_server)
    assert not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in runSig.parameters.values()), (
        "run_server 同样存在被忽略的 **kwargs（同根因）"
    )
